"""Comando CLI para testar geração local de capa 1200x1200, cards HTML e vídeos MP4 (9:16 e 1:1)."""
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.catalog.models import OptimizationProposal
from apps.media_studio.models import MediaAsset
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)


class Command(BaseCommand):
    """Gera capa 1200x1200, cards informativos (Playwright) e vídeos MP4 (FFmpeg + TTS) para uma proposta."""

    help = "Executa o pipeline local de imagens e/ou vídeos (9:16 e 1:1) para uma OptimizationProposal."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--proposal-id",
            type=int,
            required=True,
            help="ID da OptimizationProposal para gerar os ativos de mídia.",
        )
        parser.add_argument(
            "--source-image",
            type=str,
            default=None,
            help="Caminho local opcional de uma foto ou pasta de fotos do produto.",
        )
        parser.add_argument(
            "--use-sample-image",
            action="store_true",
            default=False,
            help="Gera uma imagem sintética via Pillow caso o anúncio seja mockado sem fotos reais.",
        )
        parser.add_argument(
            "--include-videos",
            action="store_true",
            default=False,
            help="Gera também os vídeos MP4 9:16 e 1:1 após gerar as imagens.",
        )
        parser.add_argument(
            "--videos-only",
            action="store_true",
            default=False,
            help="Gera apenas os vídeos MP4 9:16 e 1:1 reaproveitando as imagens já prontas da proposta.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        proposal_id: int = options["proposal_id"]
        source_image: str | None = options.get("source_image")
        use_sample_image: bool = bool(options.get("use_sample_image"))
        include_videos: bool = bool(options.get("include_videos"))
        videos_only: bool = bool(options.get("videos_only"))

        try:
            proposal = OptimizationProposal.objects.select_related(
                "listing",
                "baseline_snapshot",
            ).get(pk=proposal_id)
        except OptimizationProposal.DoesNotExist as exc:
            raise CommandError(
                f"OptimizationProposal com ID={proposal_id} não encontrada."
            ) from exc

        self.stdout.write(
            self.style.NOTICE(
                f"Iniciando Estúdio de Mídia para Proposta #{proposal.pk} "
                f"({proposal.listing.external_id} - {proposal.proposed_title})..."
            )
        )

        generated_assets: list[MediaAsset] = []

        try:
            if not videos_only:
                img_assets = generate_images_for_proposal(
                    proposal=proposal,
                    source_image_path=source_image,
                    use_sample_image=use_sample_image,
                )
                generated_assets.extend(img_assets)

            if include_videos or videos_only:
                vid_assets = generate_videos_for_proposal(proposal=proposal)
                generated_assets.extend(vid_assets)
        except Exception as exc:
            raise CommandError(f"Falha ao gerar mídia: {exc}") from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"\nSucesso! {len(generated_assets)} ativo(s) de mídia gerado(s) para a Proposta #{proposal.pk}:"
            )
        )
        for asset in generated_assets:
            file_path = asset.file.path if asset.file else "N/A"
            file_url = asset.file.url if asset.file else "N/A"
            meta = asset.metadata_json or {}
            extra_info = ""
            if "duration_seconds" in meta:
                extra_info = f" | duração={meta['duration_seconds']}s | áudio={meta.get('has_audio')}"
            self.stdout.write(
                f" - [{asset.asset_type}] {asset.width}x{asset.height}px "
                f"({asset.file_size_bytes} bytes){extra_info}\n"
                f"   Arquivo: {file_path}\n"
                f"   URL Local: http://127.0.0.1:8000{file_url}"
            )
