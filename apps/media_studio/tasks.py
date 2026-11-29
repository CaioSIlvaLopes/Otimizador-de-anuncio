"""Tasks Celery do estúdio local de mídia (isoladas estritamente na fila queue_media)."""
from typing import Any

from celery import shared_task

from apps.catalog.models import OptimizationProposal
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)


@shared_task(
    name="apps.media_studio.tasks.generate_proposal_images_task",
    queue="queue_media",
)
def generate_proposal_images_task(
    proposal_id: int,
    source_image_path: str | None = None,
    use_sample_image: bool = False,
    card_theme: str = "light",
    rembg_model: str | None = None,
    add_contact_shadow: bool = True,
) -> dict[str, Any]:
    """Executa a geração local de capa 1200x1200 e 3 cards informativos na fila queue_media."""
    try:
        proposal = OptimizationProposal.objects.select_related(
            "listing",
            "baseline_snapshot",
        ).get(pk=proposal_id)
    except OptimizationProposal.DoesNotExist:
        return {
            "status": "error",
            "proposal_id": proposal_id,
            "error": f"OptimizationProposal ID={proposal_id} não encontrada.",
        }

    try:
        assets = generate_images_for_proposal(
            proposal=proposal,
            source_image_path=source_image_path,
            use_sample_image=use_sample_image,
            card_theme=card_theme,
            rembg_model=rembg_model,
            add_contact_shadow=add_contact_shadow,
        )
        return {
            "status": "ok",
            "proposal_id": proposal.pk,
            "assets_generated": [
                {
                    "id": a.pk,
                    "asset_type": a.asset_type,
                    "file": a.file.name if a.file else "",
                    "width": a.width,
                    "height": a.height,
                }
                for a in assets
            ],
        }
    except Exception as exc:
        return {
            "status": "failed",
            "proposal_id": proposal.pk,
            "error": str(exc),
        }


@shared_task(
    name="apps.media_studio.tasks.generate_proposal_videos_task",
    queue="queue_media",
)
def generate_proposal_videos_task(
    proposal_id: int,
    voice: str | None = None,
    rate: str = "+8%",
    motion_style: str = "ken_burns",
    bgm_path: str | None = None,
    bgm_volume: float = 0.12,
) -> dict[str, Any]:
    """Executa a geração local dos vídeos MP4 (9:16 e 1:1) com Ken Burns, TTS e .ASS na fila queue_media."""
    try:
        proposal = OptimizationProposal.objects.select_related(
            "listing",
            "baseline_snapshot",
        ).get(pk=proposal_id)
    except OptimizationProposal.DoesNotExist:
        return {
            "status": "error",
            "proposal_id": proposal_id,
            "error": f"OptimizationProposal ID={proposal_id} não encontrada.",
        }

    try:
        videos = generate_videos_for_proposal(
            proposal=proposal,
            voice=voice,
            rate=rate,
            motion_style=motion_style,
            bgm_path=bgm_path,
            bgm_volume=bgm_volume,
        )
        return {
            "status": "ok",
            "proposal_id": proposal.pk,
            "videos_generated": [
                {
                    "id": v.pk,
                    "asset_type": v.asset_type,
                    "file": v.file.name if v.file else "",
                    "width": v.width,
                    "height": v.height,
                }
                for v in videos
            ],
        }
    except Exception as exc:
        return {
            "status": "failed",
            "proposal_id": proposal.pk,
            "error": str(exc),
        }
