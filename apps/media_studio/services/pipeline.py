"""Orquestrador do pipeline local de imagens (rembg + Pillow + Playwright) e vídeos (FFmpeg + TTS)."""
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image

from apps.agents.client import download_listing_images
from apps.catalog.models import OptimizationProposal
from apps.governance.models import DailyQuotaLog
from apps.media_studio.models import (
    MediaAsset,
    MediaAssetStatus,
    MediaAssetType,
)
from apps.media_studio.services.card_studio import (
    build_benefits_card_html,
    build_package_card_html,
    build_specs_card_html,
    render_html_to_image,
    resolve_card_theme,
)
from apps.media_studio.services.cover_studio import (
    build_synthetic_sample_image,
    build_white_bg_cover,
    extract_product_cutout,
    resolve_rembg_model_name,
    save_cutout_png,
)
from apps.media_studio.services.video_studio import (
    ASPECT_RATIO_DIMENSIONS,
    build_ass_subtitles,
    extract_script_segments,
    render_product_video,
    resolve_motion_style,
    resolve_tts_rate,
    resolve_tts_voice,
    synthesize_narration_and_subtitles,
)


def _resolve_source_image_bytes(
    proposal: OptimizationProposal,
    source_image_path: str | None = None,
    use_sample_image: bool = False,
) -> bytes:
    """Obtém os bytes da imagem fonte: arquivo ou pasta local -> snapshot do anúncio -> imagem sintética."""
    if source_image_path:
        path_obj = Path(source_image_path)
        if path_obj.exists() and path_obj.is_dir():
            valid_exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
            candidates = sorted(
                f
                for f in path_obj.iterdir()
                if f.is_file() and f.suffix.lower() in valid_exts
            )
            if not candidates:
                raise FileNotFoundError(
                    f"Nenhuma imagem (.jpg, .png, .webp) encontrada dentro da pasta: {source_image_path}"
                )
            return candidates[0].read_bytes()
        if not path_obj.exists() or not path_obj.is_file():
            raise FileNotFoundError(
                f"Arquivo de imagem fonte não encontrado: {source_image_path}"
            )
        return path_obj.read_bytes()

    raw_item = (
        proposal.baseline_snapshot.raw_item_json
        if proposal.baseline_snapshot_id
        else {}
    )
    if isinstance(raw_item, dict):
        local_snap_img = raw_item.get("local_source_image_path")
        if local_snap_img and isinstance(local_snap_img, str):
            snap_path = Path(local_snap_img)
            if snap_path.exists() and snap_path.is_file():
                return snap_path.read_bytes()

    downloaded = download_listing_images(raw_item or {}, max_images=1)
    if downloaded:
        return downloaded[0][0]

    if use_sample_image:
        return build_synthetic_sample_image()

    raise ValueError(
        f"Nenhuma imagem encontrada para o anúncio {proposal.listing.external_id}. "
        "Informe --source-image=<caminho> ou --use-sample-image."
    )


def _sync_proposal_media_assets_json(
    proposal: OptimizationProposal,
    extra_options: dict[str, Any] | None = None,
) -> None:
    """Sincroniza proposal.media_assets_json com todos os MediaAssets READY vinculados à proposta."""
    all_assets = list(
        proposal.media_assets.filter(status=MediaAssetStatus.READY).order_by("id")
    )
    current_json = (
        dict(proposal.media_assets_json)
        if isinstance(proposal.media_assets_json, dict)
        else {}
    )
    if extra_options:
        current_json["studio_options"] = extra_options
    current_json["assets"] = [
        {
            "id": a.pk,
            "asset_type": a.asset_type,
            "label": a.get_asset_type_display(),
            "status": a.status,
            "url": a.file.url if a.file else "",
            "path": a.file.name if a.file else "",
            "width": a.width,
            "height": a.height,
            "file_size_bytes": a.file_size_bytes,
            "external_media_id": a.external_media_id,
            "metadata": a.metadata_json or {},
        }
        for a in all_assets
    ]
    proposal.media_assets_json = current_json
    proposal.save(update_fields=["media_assets_json", "updated_at"])


def _persist_media_asset(
    *,
    proposal: OptimizationProposal,
    asset_type: str,
    file_name: str,
    file_bytes: bytes,
    width: int | None = None,
    height: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> MediaAsset:
    """Salva ou substitui o MediaAsset do tipo informado para a proposta."""
    if width is None or height is None:
        with Image.open(BytesIO(file_bytes)) as img:
            width, height = img.size

    asset, _ = MediaAsset.objects.update_or_create(
        proposal=proposal,
        asset_type=asset_type,
        defaults={
            "status": MediaAssetStatus.READY,
            "width": int(width),
            "height": int(height),
            "file_size_bytes": len(file_bytes),
            "metadata_json": metadata or {},
            "error_message": "",
        },
    )
    asset.file.save(file_name, ContentFile(file_bytes), save=True)
    return asset


def generate_images_for_proposal(
    proposal: OptimizationProposal,
    source_image_path: str | None = None,
    use_sample_image: bool = False,
    card_theme: str = "light",
    rembg_model: str | None = None,
    add_contact_shadow: bool = True,
) -> list[MediaAsset]:
    """Gera CUTOUT_PNG, WHITE_BG_COVER, INFO_CARD_BENEFITS, INFO_CARD_SPECS e INFO_CARD_PACKAGE."""
    source_bytes = _resolve_source_image_bytes(
        proposal=proposal,
        source_image_path=source_image_path,
        use_sample_image=use_sample_image,
    )

    resolved_theme = resolve_card_theme(card_theme)
    resolved_model = resolve_rembg_model_name(rembg_model)
    shadow_enabled = bool(add_contact_shadow)
    ext_id = proposal.listing.external_id.lower()

    common_meta = {
        "card_theme": resolved_theme,
        "rembg_model": resolved_model,
        "add_contact_shadow": shadow_enabled,
    }

    # 1. Remoção de fundo única (rembg no modelo escolhido) + refine_cutout_edges
    cutout_image = extract_product_cutout(
        source_bytes,
        model_name=resolved_model,
    )
    cutout_png_bytes = save_cutout_png(cutout_image)

    cutout_asset = _persist_media_asset(
        proposal=proposal,
        asset_type=MediaAssetType.CUTOUT_PNG,
        file_name=f"{ext_id}_cutout_p{proposal.pk}.png",
        file_bytes=cutout_png_bytes,
        metadata={**common_meta, "engine": "rembg+pillow"},
    )

    # 2. Capa Fundo Branco Puro #FFFFFF 1200x1200 (com sombra de contato suave opcional)
    cover_jpeg_bytes = build_white_bg_cover(
        cutout_image=cutout_image,
        canvas_size=1200,
        padding_ratio=0.08,
        add_contact_shadow=shadow_enabled,
    )
    cover_asset = _persist_media_asset(
        proposal=proposal,
        asset_type=MediaAssetType.WHITE_BG_COVER,
        file_name=f"{ext_id}_cover_1200x1200_p{proposal.pk}.jpg",
        file_bytes=cover_jpeg_bytes,
        metadata={
            **common_meta,
            "engine": "pillow",
            "canvas": "1200x1200",
            "background": "#FFFFFF",
        },
    )

    # 3. Card Informativo 1 — Benefícios (HTML/CSS -> Playwright 1200x1200)
    benefits_html = build_benefits_card_html(
        proposal=proposal,
        cutout_png_bytes=cutout_png_bytes,
        card_theme=resolved_theme,
    )
    benefits_png_bytes = render_html_to_image(
        html_content=benefits_html,
        width=1200,
        height=1200,
    )
    benefits_asset = _persist_media_asset(
        proposal=proposal,
        asset_type=MediaAssetType.INFO_CARD_BENEFITS,
        file_name=f"{ext_id}_card_benefits_{resolved_theme}_1200x1200_p{proposal.pk}.png",
        file_bytes=benefits_png_bytes,
        metadata={
            **common_meta,
            "engine": "playwright_chromium",
            "template": "card_benefits.html",
        },
    )

    # 4. Card Informativo 2 — Ficha Técnica (HTML/CSS -> Playwright 1200x1200)
    specs_html = build_specs_card_html(
        proposal=proposal,
        cutout_png_bytes=cutout_png_bytes,
        card_theme=resolved_theme,
    )
    specs_png_bytes = render_html_to_image(
        html_content=specs_html,
        width=1200,
        height=1200,
    )
    specs_asset = _persist_media_asset(
        proposal=proposal,
        asset_type=MediaAssetType.INFO_CARD_SPECS,
        file_name=f"{ext_id}_card_specs_{resolved_theme}_1200x1200_p{proposal.pk}.png",
        file_bytes=specs_png_bytes,
        metadata={
            **common_meta,
            "engine": "playwright_chromium",
            "template": "card_specs.html",
        },
    )

    # 5. Card Informativo 3 — Conteúdo da Embalagem & Uso Prático (HTML/CSS -> Playwright 1200x1200)
    package_html = build_package_card_html(
        proposal=proposal,
        cutout_png_bytes=cutout_png_bytes,
        card_theme=resolved_theme,
    )
    package_png_bytes = render_html_to_image(
        html_content=package_html,
        width=1200,
        height=1200,
    )
    package_asset = _persist_media_asset(
        proposal=proposal,
        asset_type=MediaAssetType.INFO_CARD_PACKAGE,
        file_name=f"{ext_id}_card_package_{resolved_theme}_1200x1200_p{proposal.pk}.png",
        file_bytes=package_png_bytes,
        metadata={
            **common_meta,
            "engine": "playwright_chromium",
            "template": "card_package.html",
        },
    )

    assets = [
        cutout_asset,
        cover_asset,
        benefits_asset,
        specs_asset,
        package_asset,
    ]
    _sync_proposal_media_assets_json(proposal, extra_options=common_meta)
    DailyQuotaLog.get_today().record_media_job(count=1)

    return assets


def generate_videos_for_proposal(
    proposal: OptimizationProposal,
    formats: tuple[str, ...] = ("9:16", "1:1"),
    voice: str | None = None,
    rate: str = "+8%",
    motion_style: str = "ken_burns",
    bgm_path: str | Path | None = None,
    bgm_volume: float = 0.12,
) -> list[MediaAsset]:
    """Gera vídeos MP4 (9:16 e 1:1) com Ken Burns + xfade, TTS PT-BR (voz/rate), legendas .ass e BGM."""
    ordered_types = [
        MediaAssetType.WHITE_BG_COVER,
        MediaAssetType.INFO_CARD_BENEFITS,
        MediaAssetType.INFO_CARD_SPECS,
        MediaAssetType.INFO_CARD_PACKAGE,
    ]
    ready_images_map: dict[str, MediaAsset] = {
        a.asset_type: a
        for a in proposal.media_assets.filter(
            asset_type__in=ordered_types,
            status=MediaAssetStatus.READY,
        )
        if a.file
    }

    image_paths: list[Path] = []
    for t in ordered_types:
        asset = ready_images_map.get(t)
        if asset and asset.file:
            p = Path(asset.file.path)
            if p.exists():
                image_paths.append(p)

    if not image_paths:
        raise ValueError(
            f"A Proposta #{proposal.pk} ainda não possui imagens prontas (Capa/Cards). "
            "Execute primeiro a geração de imagens."
        )

    segments = extract_script_segments(proposal)
    resolved_voice = resolve_tts_voice(voice)
    resolved_rate = resolve_tts_rate(rate)
    resolved_motion = resolve_motion_style(motion_style)
    safe_bgm_vol = max(0.05, min(0.30, float(bgm_volume or 0.12)))
    ext_id = proposal.listing.external_id.lower()
    created_videos: list[MediaAsset] = []

    format_to_asset_type = {
        "9:16": MediaAssetType.VIDEO_VERTICAL_9_16,
        "1:1": MediaAssetType.VIDEO_SQUARE_1_1,
    }

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        audio_path, ass_path, total_duration = synthesize_narration_and_subtitles(
            segments=segments,
            output_dir=tmp_dir,
            voice=resolved_voice,
            rate=resolved_rate,
            aspect_ratio="9:16",
        )
        has_tts_audio = bool(audio_path is not None and audio_path.exists())
        has_bgm = bool(bgm_path and Path(bgm_path).exists())

        for aspect_ratio in formats:
            if aspect_ratio not in format_to_asset_type:
                continue
            asset_type = format_to_asset_type[aspect_ratio]
            width, height = ASPECT_RATIO_DIMENSIONS[aspect_ratio]
            ratio_slug = aspect_ratio.replace(":", "_")
            out_mp4 = tmp_dir / f"video_{ratio_slug}.mp4"

            # Gera o arquivo .ass específico da resolução/MarginV do formato atual
            ratio_ass_path: Path | None = ass_path
            if ass_path is not None:
                ratio_ass_path = tmp_dir / f"subs_{ratio_slug}.ass"
                build_ass_subtitles(
                    segments=segments,
                    total_duration=total_duration,
                    aspect_ratio=aspect_ratio,
                    output_path=ratio_ass_path,
                )

            render_info = render_product_video(
                image_paths=image_paths,
                audio_path=audio_path,
                subtitle_path=ratio_ass_path,
                aspect_ratio=aspect_ratio,
                output_path=out_mp4,
                total_duration=total_duration,
                captions=segments,
                motion_style=resolved_motion,
                bgm_path=bgm_path,
                bgm_volume=safe_bgm_vol,
            )

            video_bytes = (
                out_mp4.read_bytes()
                if out_mp4.exists()
                else b"\x00\x00\x00\x18ftypmp42"
            )

            metadata: dict[str, Any] = {
                "engine": "ffmpeg+edge_tts+ass",
                "aspect_ratio": aspect_ratio,
                "duration_seconds": render_info.get(
                    "duration_seconds",
                    total_duration,
                ),
                "has_audio": has_tts_audio or has_bgm,
                "voice": resolved_voice if has_tts_audio else "fallback_silent_subtitles",
                "rate": resolved_rate,
                "motion_style": resolved_motion,
                "has_bgm": has_bgm,
                "bgm_volume": safe_bgm_vol if has_bgm else 0.0,
            }
            if not has_tts_audio:
                metadata["tts_warning"] = (
                    "Narração TTS indisponível (modo offline); vídeo gerado com legendas .ASS sincronizadas."
                )

            video_asset = _persist_media_asset(
                proposal=proposal,
                asset_type=asset_type,
                file_name=f"{ext_id}_video_{ratio_slug}_{width}x{height}_p{proposal.pk}.mp4",
                file_bytes=video_bytes,
                width=width,
                height=height,
                metadata=metadata,
            )
            created_videos.append(video_asset)

    _sync_proposal_media_assets_json(proposal)
    DailyQuotaLog.get_today().record_media_job(count=1)
    return created_videos
