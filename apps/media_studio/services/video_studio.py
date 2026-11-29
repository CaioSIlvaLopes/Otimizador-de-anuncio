"""Estúdio de Vídeo Curto Local (FFmpeg Ken Burns + xfade + edge-tts PT-BR + Legendas .ASS Mobile + BGM)."""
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
VIDEO_FPS = 25
XFADE_DURATION = 0.45

ALLOWED_TTS_VOICES: dict[str, str] = {
    "pt-BR-FranciscaNeural": "Francisca — Feminina (Padrão)",
    "pt-BR-AntonioNeural": "Antônio — Masculina",
    "pt-BR-ThalitaMultilingualNeural": "Thalita — Feminina Dinâmica",
}

ALLOWED_TTS_RATES: tuple[str, ...] = ("-5%", "+0%", "+8%", "+15%")
ALLOWED_MOTION_STYLES: tuple[str, ...] = ("ken_burns", "static")


def resolve_ffmpeg_binary() -> str:
    """Resolve o executável do FFmpeg na ordem: settings.FFMPEG_BIN -> PATH -> imageio-ffmpeg."""
    configured = str(getattr(settings, "FFMPEG_BIN", "") or "").strip()
    if configured and Path(configured).exists():
        return configured

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def resolve_tts_voice(voice: str | None = None) -> str:
    """Valida a voz PT-BR contra a whitelist segura, com fallback para pt-BR-FranciscaNeural."""
    default_voice = (
        str(getattr(settings, "TTS_VOICE", "pt-BR-FranciscaNeural")).strip()
        or "pt-BR-FranciscaNeural"
    )
    candidate = str(voice or default_voice).strip()
    if candidate not in ALLOWED_TTS_VOICES:
        return "pt-BR-FranciscaNeural"
    return candidate


def resolve_tts_rate(rate: str | None = None) -> str:
    """Valida a velocidade do TTS contra ALLOWED_TTS_RATES, com default '+8%'."""
    candidate = str(rate or "+8%").strip()
    if candidate not in ALLOWED_TTS_RATES:
        return "+8%"
    return candidate


def resolve_motion_style(motion_style: str | None = None) -> str:
    """Valida o estilo de movimento ('ken_burns' ou 'static')."""
    candidate = str(motion_style or "ken_burns").strip().lower()
    if candidate not in ALLOWED_MOTION_STYLES:
        return "ken_burns"
    return candidate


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


def wrap_subtitle_text(
    text: str,
    aspect_ratio: str = "9:16",
    max_chars_per_line: int | None = None,
) -> str:
    """Quebra frases longas em no máximo 2 linhas equilibradas usando \\N no padrão ASS."""
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return ""

    limit = max_chars_per_line or (28 if aspect_ratio == "9:16" else 34)
    if len(cleaned) <= limit:
        return cleaned

    words = cleaned.split(" ")
    if len(words) == 1:
        return cleaned[: limit * 2]

    # Encontra o ponto de divisão mais equilibrado entre 2 linhas
    mid_char = len(cleaned) // 2
    best_idx = 1
    best_dist = len(cleaned)
    running_len = 0
    for idx in range(1, len(words)):
        running_len = len(" ".join(words[:idx]))
        dist = abs(running_len - mid_char)
        if dist < best_dist:
            best_dist = dist
            best_idx = idx

    line_1 = " ".join(words[:best_idx]).strip()
    line_2 = " ".join(words[best_idx:]).strip()
    max_total_line = limit + 10
    if len(line_1) > max_total_line:
        line_1 = line_1[: max_total_line - 1].rstrip() + "…"
    if len(line_2) > max_total_line:
        line_2 = line_2[: max_total_line - 1].rstrip() + "…"
    return f"{line_1}\\N{line_2}"


def _format_ass_timestamp(seconds: float) -> str:
    """Converte segundos float para o formato ASS H:MM:SS.cc (centésimos)."""
    total_cs = max(0, int(round(seconds * 100)))
    hours = total_cs // 360_000
    rem = total_cs % 360_000
    minutes = rem // 6_000
    rem = rem % 6_000
    secs = rem // 100
    centis = rem % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def build_ass_subtitles(
    segments: list[str],
    total_duration: float,
    aspect_ratio: str = "9:16",
    output_path: Path | None = None,
) -> str:
    """Gera o conteúdo completo de legendas .ASS calibrado para mobile (9:16 ou 1:1)."""
    width, height = ASPECT_RATIO_DIMENSIONS.get(aspect_ratio, (1080, 1920))
    font_size = 56 if aspect_ratio == "9:16" else 46
    margin_v = 320 if aspect_ratio == "9:16" else 90

    clean_segments = [s.strip() for s in segments if s and str(s).strip()]
    if not clean_segments:
        clean_segments = ["Produto selecionado com especificações verificadas."]

    safe_total = max(3.0, float(total_duration or 9.0))
    total_chars = sum(max(1, len(s)) for s in clean_segments)
    current_time = 0.0

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Arial,{font_size},&H00FFFFFF,&H00F6823B,&H00190F0B,&HB4190F0B,"
        f"-1,0,0,0,100,100,0,0,3,18,0,2,60,60,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events: list[str] = []
    for idx, text in enumerate(clean_segments, start=1):
        weight = max(1, len(text)) / float(total_chars)
        seg_duration = max(1.5, safe_total * weight)
        end_time = (
            safe_total
            if idx == len(clean_segments)
            else min(safe_total, current_time + seg_duration)
        )
        start_ts = _format_ass_timestamp(current_time)
        end_ts = _format_ass_timestamp(max(current_time + 0.5, end_time))
        wrapped = wrap_subtitle_text(text, aspect_ratio=aspect_ratio)
        events.append(f"Dialogue: 0,{start_ts},{end_ts},Default,,0,0,0,,{wrapped}")
        current_time = end_time

    ass_content = header + "\n".join(events) + "\n"
    if output_path is not None:
        output_path.write_text(ass_content, encoding="utf-8")
    return ass_content


async def _run_edge_tts(
    text: str,
    voice: str,
    rate: str,
    audio_path: Path,
) -> None:
    """Executa a síntese neural PT-BR via edge-tts com controle de voz e ritmo."""
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(audio_path))


def _estimate_duration(segments: list[str], rate: str = "+8%") -> float:
    """Calcula a duração total estimada da narração ajustada pela velocidade do TTS."""
    total_chars = sum(len(s) for s in segments)
    chars_per_sec = 14.2 if rate in ("+8%", "+15%") else 13.0
    by_chars = total_chars / chars_per_sec
    by_scenes = max(1, len(segments)) * DEFAULT_SCENE_DURATION
    return round(max(6.0, by_chars, by_scenes), 2)


def synthesize_narration_and_subtitles(
    segments: list[str],
    output_dir: Path,
    voice: str | None = None,
    rate: str = "+8%",
    aspect_ratio: str = "9:16",
) -> tuple[Path | None, Path | None, float]:
    """Gera áudio MP3 via edge-tts (voz + rate) e legendas subs.ass (com fallback offline gracioso)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    resolved_voice = resolve_tts_voice(voice)
    resolved_rate = resolve_tts_rate(rate)

    clean_segments = [s.strip() for s in segments if s and str(s).strip()]
    if not clean_segments:
        clean_segments = ["Confira todos os detalhes deste produto."]

    total_duration = _estimate_duration(clean_segments, rate=resolved_rate)
    audio_path: Path | None = output_dir / "narration.mp3"
    ass_path = output_dir / "subs.ass"

    full_narration_text = ". ".join(clean_segments)
    try:
        asyncio.run(
            _run_edge_tts(
                full_narration_text,
                resolved_voice,
                resolved_rate,
                audio_path,
            )
        )
        if not audio_path.exists() or audio_path.stat().st_size == 0:
            audio_path = None
    except Exception:
        audio_path = None

    build_ass_subtitles(
        segments=clean_segments,
        total_duration=total_duration,
        aspect_ratio=aspect_ratio,
        output_path=ass_path,
    )
    return audio_path, ass_path, total_duration


def _prepare_framed_slide(
    source_img_path: Path,
    dest_img_path: Path,
    width: int,
    height: int,
    caption_text: str = "",
    aspect_ratio: str = "9:16",
    draw_caption_overlay: bool = False,
) -> None:
    """Padroniza a imagem sobre canvas #0b0f19 preservando proporção (e legenda de backup opcional)."""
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

    if draw_caption_overlay and caption_text:
        draw = ImageDraw.Draw(canvas)
        margin_v = 320 if aspect_ratio == "9:16" else 90
        bar_h = 130 if aspect_ratio == "9:16" else 104
        bar_y1 = height - margin_v
        bar_y0 = max(40, bar_y1 - bar_h)
        draw.rounded_rectangle(
            [(56, bar_y0), (width - 56, bar_y1)],
            radius=18,
            fill=(11, 15, 25),
            outline=(59, 130, 246),
            width=3,
        )
        font = ImageFont.load_default()
        lines = wrap_subtitle_text(caption_text, aspect_ratio=aspect_ratio).split("\\N")
        for line_idx, line_str in enumerate(lines[:2]):
            draw.text(
                (84, bar_y0 + 28 + line_idx * 34),
                line_str,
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
    motion_style: str = "ken_burns",
    bgm_path: str | Path | None = None,
    bgm_volume: float = 0.12,
) -> dict[str, Any]:
    """Renderiza vídeo MP4 (9:16 ou 1:1) com Ken Burns (zoompan), xfade, legendas .ass e mixagem BGM."""
    if aspect_ratio not in ASPECT_RATIO_DIMENSIONS:
        raise ValueError(
            f"Formato de vídeo inválido '{aspect_ratio}'. Use '9:16' ou '1:1'."
        )
    if not image_paths:
        raise ValueError("É necessária ao menos uma imagem para renderizar o vídeo.")

    width, height = ASPECT_RATIO_DIMENSIONS[aspect_ratio]
    safe_duration = max(3.0, float(total_duration or 9.0))
    resolved_motion = resolve_motion_style(motion_style)
    safe_bgm_vol = max(0.05, min(0.30, float(bgm_volume or 0.12)))
    ffmpeg_bin = resolve_ffmpeg_binary()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_str:
        work_dir = Path(tmp_str)
        num_slides = len(image_paths)
        slide_names: list[str] = []

        for idx, img_path in enumerate(image_paths):
            slide_name = f"slide_{idx}.png"
            local_slide = work_dir / slide_name
            cap = captions[idx] if captions and idx < len(captions) else ""
            if img_path.exists():
                _prepare_framed_slide(
                    img_path,
                    local_slide,
                    width,
                    height,
                    caption_text=cap,
                    aspect_ratio=aspect_ratio,
                    draw_caption_overlay=False,
                )
            else:
                Image.new("RGB", (width, height), (11, 15, 25)).save(
                    local_slide,
                    format="PNG",
                )
            slide_names.append(slide_name)

        # Prepara arquivo de legenda relativo subs.ass no diretório temporário (seguro no Windows)
        has_local_ass = False
        local_ass = work_dir / "subs.ass"
        if subtitle_path is not None:
            if subtitle_path.exists() and subtitle_path.suffix.lower() == ".ass":
                shutil.copyfile(subtitle_path, local_ass)
            else:
                build_ass_subtitles(
                    segments=captions or ["Especificações verificadas"],
                    total_duration=safe_duration,
                    aspect_ratio=aspect_ratio,
                    output_path=local_ass,
                )
            has_local_ass = True

        has_narration = False
        if audio_path is not None and audio_path.exists():
            local_audio = work_dir / "narration.mp3"
            if audio_path.resolve() != local_audio.resolve():
                shutil.copyfile(audio_path, local_audio)
            has_narration = True

        has_bgm = False
        if bgm_path:
            bgm_path_obj = Path(bgm_path)
            if bgm_path_obj.exists() and bgm_path_obj.is_file():
                local_bgm = work_dir / "bgm_track.mp3"
                if bgm_path_obj.resolve() != local_bgm.resolve():
                    shutil.copyfile(bgm_path_obj, local_bgm)
                has_bgm = True

        def _build_command(include_ass_filter: bool) -> list[str]:
            cmd: list[str] = [ffmpeg_bin, "-y"]
            filter_parts: list[str] = []

            if resolved_motion == "ken_burns":
                for s_name in slide_names:
                    cmd.extend(["-i", s_name])

                overlap_total = (
                    (num_slides - 1) * XFADE_DURATION if num_slides >= 2 else 0.0
                )
                clip_dur = (safe_duration + overlap_total) / float(num_slides)
                clip_frames = max(VIDEO_FPS, int(round(clip_dur * VIDEO_FPS)))
                actual_clip_dur = clip_frames / float(VIDEO_FPS)

                for idx in range(num_slides):
                    if idx % 2 == 0:
                        z_expr = "min(zoom+0.0008,1.07)"
                    else:
                        z_expr = "if(eq(on,1),1.07,max(1.00,zoom-0.0008))"

                    filter_parts.append(
                        f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0b0f19,"
                        f"zoompan=z='{z_expr}':d={clip_frames}:"
                        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                        f"s={width}x{height}:fps={VIDEO_FPS},format=yuv420p[v{idx}]"
                    )

                if num_slides >= 2:
                    prev_label = "v0"
                    for idx in range(1, num_slides):
                        offset = max(
                            0.1,
                            round(idx * (actual_clip_dur - XFADE_DURATION), 2),
                        )
                        out_label = f"vx{idx}"
                        filter_parts.append(
                            f"[{prev_label}][v{idx}]xfade=transition=fade:"
                            f"duration={XFADE_DURATION}:offset={offset:.2f}[{out_label}]"
                        )
                        prev_label = out_label
                    last_video_label = prev_label
                else:
                    last_video_label = "v0"

                if include_ass_filter and has_local_ass:
                    filter_parts.append(
                        f"[{last_video_label}]ass=subs.ass[vout]"
                    )
                else:
                    filter_parts.append(f"[{last_video_label}]null[vout]")

                next_input_idx = num_slides
            else:
                # Modo static (corte direto ultra-rápido via concat demuxer)
                slide_dur = round(safe_duration / float(num_slides), 2)
                concat_lines: list[str] = []
                for s_name in slide_names:
                    concat_lines.append(f"file '{s_name}'")
                    concat_lines.append(f"duration {slide_dur:.2f}")
                concat_lines.append(f"file '{slide_names[-1]}'")
                (work_dir / "slides.txt").write_text(
                    "\n".join(concat_lines),
                    encoding="utf-8",
                )
                cmd.extend(["-f", "concat", "-safe", "0", "-i", "slides.txt"])
                base_static = (
                    f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0b0f19"
                )
                if include_ass_filter and has_local_ass:
                    filter_parts.append(f"{base_static},ass=subs.ass[vout]")
                else:
                    filter_parts.append(f"{base_static}[vout]")
                next_input_idx = 1

            narr_idx: int | None = None
            if has_narration:
                narr_idx = next_input_idx
                next_input_idx += 1
                cmd.extend(["-i", "narration.mp3"])

            bgm_idx: int | None = None
            if has_bgm:
                bgm_idx = next_input_idx
                next_input_idx += 1
                cmd.extend(["-stream_loop", "-1", "-i", "bgm_track.mp3"])

            fade_out_st = max(0.5, round(safe_duration - 1.0, 2))
            audio_map_args: list[str] = []

            if narr_idx is not None and bgm_idx is not None:
                filter_parts.append(
                    f"[{bgm_idx}:a]atrim=0:{safe_duration:.2f},"
                    f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_st:.2f}:d=1.0,"
                    f"volume={safe_bgm_vol:.2f}[bgm]"
                )
                filter_parts.append(
                    f"[{narr_idx}:a][bgm]amix=inputs=2:duration=first:"
                    f"dropout_transition=2:normalize=0[aout]"
                )
                audio_map_args = ["-map", "[aout]", "-c:a", "aac"]
            elif narr_idx is not None:
                audio_map_args = [
                    "-map",
                    f"{narr_idx}:a",
                    "-c:a",
                    "aac",
                    "-shortest",
                ]
            elif bgm_idx is not None:
                filter_parts.append(
                    f"[{bgm_idx}:a]atrim=0:{safe_duration:.2f},"
                    f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_st:.2f}:d=1.0,"
                    f"volume=0.25[aout]"
                )
                audio_map_args = ["-map", "[aout]", "-c:a", "aac"]

            cmd.extend(
                [
                    "-filter_complex",
                    ";".join(filter_parts),
                    "-map",
                    "[vout]",
                    *audio_map_args,
                    "-t",
                    f"{safe_duration:.2f}",
                    "-r",
                    str(VIDEO_FPS),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(output_path.resolve()),
                ]
            )
            return cmd

        primary_cmd = _build_command(include_ass_filter=True)
        proc = subprocess.run(
            primary_cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            check=False,
        )

        # Fallback automático caso o binário portátil do FFmpeg não tenha libass compilado
        if proc.returncode != 0 and has_local_ass:
            for idx, img_path in enumerate(image_paths):
                if img_path.exists():
                    cap = captions[idx] if captions and idx < len(captions) else ""
                    _prepare_framed_slide(
                        img_path,
                        work_dir / slide_names[idx],
                        width,
                        height,
                        caption_text=cap,
                        aspect_ratio=aspect_ratio,
                        draw_caption_overlay=True,
                    )
            fallback_cmd = _build_command(include_ass_filter=False)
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
        "motion_style": resolved_motion,
        "has_audio": has_narration or has_bgm,
        "has_bgm": has_bgm,
        "bgm_volume": safe_bgm_vol if has_bgm else 0.0,
        "output_path": str(output_path),
    }
