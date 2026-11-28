"""Estúdio de Vídeo Curto Local (FFmpeg + edge-tts PT-BR + Legendas SRT em 9:16 e 1:1)."""
import asyncio
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import edge_tts
import imageio_ffmpeg
from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

from apps.catalog.models import OptimizationProposal

ASPECT_RATIO_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
}
DEFAULT_SCENE_DURATION = 3.5


def resolve_ffmpeg_binary() -> str:
    """Resolve o executável do FFmpeg na ordem: settings.FFMPEG_BIN -> PATH -> imageio-ffmpeg."""
    configured = str(getattr(settings, "FFMPEG_BIN", "") or "").strip()
    if configured and Path(configured).exists():
        return configured

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def extract_script_segments(proposal: OptimizationProposal) -> list[str]:
    """Extrai os blocos de fala do video_script_json com fallback para título + card_highlights."""
    script = (
        proposal.video_script_json
        if isinstance(proposal.video_script_json, dict)
        else {}
    )
    segments: list[str] = []

    hook = str(script.get("hook") or "").strip()
    if hook:
        segments.append(hook)

    scenes = script.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            text = str(scene or "").strip()
            if text:
                segments.append(text)

    cta = str(script.get("cta") or "").strip()
    if cta:
        segments.append(cta)

    if not segments:
        if proposal.proposed_title:
            segments.append(str(proposal.proposed_title).strip())
        highlights = (
            proposal.card_highlights_json
            if isinstance(proposal.card_highlights_json, list)
            else []
        )
        for hl in highlights[:3]:
            text = str(hl or "").strip()
            if text:
                segments.append(text)

    if not segments:
        segments = ["Confira os diferenciais e especificações reais deste produto."]

    return segments


def _format_srt_timestamp(seconds: float) -> str:
    """Converte segundos float para o formato SRT HH:MM:SS,mmm."""
    total_ms = max(0, int(round(seconds * 1000)))
    hours = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    minutes = rem // 60_000
    rem = rem % 60_000
    secs = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _write_srt_file(
    segments: list[str],
    total_duration: float,
    srt_path: Path,
) -> Path:
    """Gera um arquivo .srt sincronizando a duração proporcionalmente ao tamanho de cada fala."""
    clean_segments = [s.strip() for s in segments if s and s.strip()]
    if not clean_segments:
        clean_segments = ["Produto selecionado com especificações verificadas."]

    total_chars = sum(max(1, len(s)) for s in clean_segments)
    current_time = 0.0
    srt_lines: list[str] = []

    for idx, text in enumerate(clean_segments, start=1):
        weight = max(1, len(text)) / float(total_chars)
        seg_duration = max(1.5, total_duration * weight)
        end_time = (
            total_duration
            if idx == len(clean_segments)
            else min(total_duration, current_time + seg_duration)
        )
        start_ts = _format_srt_timestamp(current_time)
        end_ts = _format_srt_timestamp(max(current_time + 0.5, end_time))
        srt_lines.append(f"{idx}\n{start_ts} --> {end_ts}\n{text}\n")
        current_time = end_time

    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")
    return srt_path


async def _run_edge_tts(text: str, voice: str, audio_path: Path) -> None:
    """Executa a síntese neural PT-BR via edge-tts."""
    communicate = edge_tts.Communicate(text=text, voice=voice)
    await communicate.save(str(audio_path))


def _estimate_duration(segments: list[str]) -> float:
    """Calcula a duração total estimada da narração (~13 caracteres/segundo, mínimo 3.5s por cena)."""
    total_chars = sum(len(s) for s in segments)
    by_chars = total_chars / 13.0
    by_scenes = max(1, len(segments)) * DEFAULT_SCENE_DURATION
    return round(max(6.0, by_chars, by_scenes), 2)


def synthesize_narration_and_subtitles(
    segments: list[str],
    output_dir: Path,
) -> tuple[Path | None, Path | None, float]:
    """Gera áudio MP3 via edge-tts e legendas subs.srt (com fallback offline gracioso)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    voice = (
        str(getattr(settings, "TTS_VOICE", "pt-BR-FranciscaNeural")).strip()
        or "pt-BR-FranciscaNeural"
    )
    clean_segments = [s.strip() for s in segments if s and s.strip()]
    if not clean_segments:
        clean_segments = ["Confira todos os detalhes deste produto."]

    total_duration = _estimate_duration(clean_segments)
    audio_path: Path | None = output_dir / "narration.mp3"
    srt_path = output_dir / "subs.srt"

    full_narration_text = ". ".join(clean_segments)
    try:
        asyncio.run(_run_edge_tts(full_narration_text, voice, audio_path))
        if not audio_path.exists() or audio_path.stat().st_size == 0:
            audio_path = None
    except Exception:
        audio_path = None

    _write_srt_file(clean_segments, total_duration, srt_path)
    return audio_path, srt_path, total_duration


def _prepare_framed_slide_with_caption(
    source_img_path: Path,
    dest_img_path: Path,
    width: int,
    height: int,
    caption_text: str = "",
) -> None:
    """Prepara o frame base na resolução alvo sobre fundo #0b0f19 com legenda nítida de backup."""
    canvas = Image.new("RGB", (width, height), (11, 15, 25))
    with Image.open(source_img_path) as src:
        rgb_src = src.convert("RGB")
        src_w, src_h = rgb_src.size
        scale = min(width / float(max(1, src_w)), height / float(max(1, src_h)))
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        resized = rgb_src.resize((new_w, new_h), resample=Image.Resampling.LANCZOS)
        offset_x = (width - new_w) // 2
        offset_y = (height - new_h) // 2
        canvas.paste(resized, (offset_x, offset_y))

    if caption_text:
        draw = ImageDraw.Draw(canvas)
        bar_h = 140 if height > 1200 else 110
        bar_y0 = height - bar_h - 36
        bar_y1 = height - 36
        draw.rounded_rectangle(
            [(40, bar_y0), (width - 40, bar_y1)],
            radius=18,
            fill=(24, 32, 48),
            outline=(59, 130, 246),
            width=3,
        )
        font = ImageFont.load_default()
        short_caption = caption_text[:85]
        draw.text(
            (72, bar_y0 + (bar_h // 2) - 8),
            short_caption,
            fill=(255, 255, 255),
            font=font,
        )

    canvas.save(dest_img_path, format="PNG")


def render_product_video(
    image_paths: list[Path],
    audio_path: Path | None,
    subtitle_path: Path | None,
    aspect_ratio: str,
    output_path: Path,
    total_duration: float,
    captions: list[str] | None = None,
) -> dict[str, Any]:
    """Renderiza vídeo MP4 (H.264 yuv420p + AAC) em 9:16 (1080x1920) ou 1:1 (1080x1080) via FFmpeg."""
    if aspect_ratio not in ASPECT_RATIO_DIMENSIONS:
        raise ValueError(
            f"Formato de vídeo inválido '{aspect_ratio}'. Use '9:16' ou '1:1'."
        )
    if not image_paths:
        raise ValueError("É necessária ao menos uma imagem para renderizar o vídeo.")

    width, height = ASPECT_RATIO_DIMENSIONS[aspect_ratio]
    safe_duration = max(3.0, float(total_duration or 9.0))
    ffmpeg_bin = resolve_ffmpeg_binary()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_str:
        work_dir = Path(tmp_str)
        slide_duration = round(safe_duration / float(len(image_paths)), 2)
        concat_lines: list[str] = []

        for idx, img_path in enumerate(image_paths):
            slide_name = f"slide_{idx}.png"
            local_slide = work_dir / slide_name
            cap = (
                captions[idx]
                if captions and idx < len(captions)
                else ""
            )
            if img_path.exists():
                _prepare_framed_slide_with_caption(
                    img_path,
                    local_slide,
                    width,
                    height,
                    caption_text=cap,
                )
            else:
                Image.new("RGB", (width, height), (11, 15, 25)).save(
                    local_slide,
                    format="PNG",
                )
            concat_lines.append(f"file '{slide_name}'")
            concat_lines.append(f"duration {slide_duration:.2f}")

        # Repete o último slide sem duration conforme especificação do concat demuxer do FFmpeg
        concat_lines.append(f"file 'slide_{len(image_paths) - 1}.png'")
        slides_txt = work_dir / "slides.txt"
        slides_txt.write_text("\n".join(concat_lines), encoding="utf-8")

        has_local_srt = False
        if subtitle_path is not None:
            local_srt = work_dir / "subs.srt"
            if subtitle_path.exists():
                shutil.copyfile(subtitle_path, local_srt)
            else:
                local_srt.write_text(
                    "1\n00:00:00,000 --> 00:00:04,000\nEspecificações verificadas\n",
                    encoding="utf-8",
                )
            has_local_srt = True

        base_vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0b0f19"
        )
        vf_with_subs = (
            f"{base_vf},subtitles=subs.srt" if has_local_srt else base_vf
        )

        def _build_cmd(vf_filter: str) -> list[str]:
            cmd: list[str] = [
                ffmpeg_bin,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                "slides.txt",
            ]
            if audio_path is not None and audio_path.exists():
                local_audio = work_dir / "narration.mp3"
                if audio_path.resolve() != local_audio.resolve():
                    shutil.copyfile(audio_path, local_audio)
                cmd.extend(["-i", "narration.mp3", "-c:a", "aac", "-shortest"])
            cmd.extend(
                [
                    "-vf",
                    vf_filter,
                    "-t",
                    f"{safe_duration:.2f}",
                    "-r",
                    "30",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(output_path.resolve()),
                ]
            )
            return cmd

        primary_cmd = _build_cmd(vf_with_subs)
        proc = subprocess.run(
            primary_cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            check=False,
        )

        # Fallback automático caso o binário portátil do FFmpeg não tenha libass compilado
        if proc.returncode != 0 and has_local_srt:
            fallback_cmd = _build_cmd(base_vf)
            proc = subprocess.run(
                fallback_cmd,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                check=False,
            )

        if proc.returncode != 0:
            raise RuntimeError(
                f"Falha ao renderizar vídeo {aspect_ratio} via FFmpeg: {proc.stderr[-500:]}"
            )

    return {
        "aspect_ratio": aspect_ratio,
        "width": width,
        "height": height,
        "duration_seconds": safe_duration,
        "has_audio": bool(audio_path is not None and audio_path.exists()),
        "output_path": str(output_path),
    }
