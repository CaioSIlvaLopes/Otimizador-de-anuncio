"""Comando CLI para testar geração local de capa 1200x1200, 3 cards HTML e vídeos MP4 (Ken Burns + .ASS + TTS)."""
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.catalog.models import OptimizationProposal
from apps.media_studio.models import MediaAsset
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)


class Command(BaseCommand):
    """Gera capa 1200x1200, 3 cards informativos (Playwright) e vídeos MP4 (FFmpeg Ken Burns + TTS) para uma proposta."""

    help = "Executa o pipeline local de imagens (tema/modelo/sombra) e/ou vídeos (voz/ritmo/Ken Burns/BGM)."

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
            "--theme",
            type=str,
            choices=["light", "dark"],
            default="light",
            help="Tema visual dos 3 cards informativos: 'light' (padrão) ou 'dark'.",
        )
        parser.add_argument(
            "--rembg-model",
            type=str,
            choices=["u2netp", "silueta", "isnet-general-use"],
            default=None,
            help="Modelo ONNX do rembg: u2netp (5MB), silueta (43MB) ou isnet-general-use (176MB).",
        )
        parser.add_argument(
            "--no-shadow",
            action="store_true",
            default=False,
            help="Desativa a sombra de contato suave sob a base do produto na capa fundo branco.",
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
        parser.add_argument(
            "--voice",
            type=str,
            default=None,
            help="Voz neural PT-BR (pt-BR-FranciscaNeural, pt-BR-AntonioNeural, pt-BR-ThalitaMultilingualNeural).",
        )
        parser.add_argument(
            "--rate",
            type=str,
            default="+8%",
            help="Velocidade da narração TTS (-5%%, +0%%, +8%%, +15%%).",
        )
        parser.add_argument(
            "--motion",
            type=str,
            choices=["ken_burns", "static"],
            default="ken_burns",
            help="Estilo de movimento do vídeo: 'ken_burns' (zoom suave + xfade) ou 'static'.",
        )
        parser.add_argument(
            "--bgm",
            type=str,
            default=None,
            help="Caminho local opcional de arquivo MP3/WAV para trilha sonora de fundo.",
        )
        parser.add_argument(
            "--bgm-volume",
            type=float,
            default=0.12,
            help="Volume da trilha sonora de fundo entre 0.05 e 0.30 (padrão: 0.12).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        proposal_id: int = options["proposal_id"]
        source_image: str | None = options.get("source_image")
        use_sample_image: bool = bool(options.get("use_sample_image"))
        card_theme: str = options.get("theme") or "light"
        rembg_model: str | None = options.get("rembg_model")
        no_shadow: bool = bool(options.get("no_shadow"))
        include_videos: bool = bool(options.get("include_videos"))
        videos_only: bool = bool(options.get("videos_only"))
        voice: str | None = options.get("voice")
        rate: str = options.get("rate") or "+8%"
        motion_style: str = options.get("motion") or "ken_burns"
        bgm_path: str | None = options.get("bgm")
        bgm_volume: float = float(options.get("bgm_volume") or 0.12)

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
                    card_theme=card_theme,
                    rembg_model=rembg_model,
                    add_contact_shadow=not no_shadow,
                )
                generated_assets.extend(img_assets)

            if include_videos or videos_only:
                vid_assets = generate_videos_for_proposal(
                    proposal=proposal,
                    voice=voice,
                    rate=rate,
                    motion_style=motion_style,
                    bgm_path=bgm_path,
                    bgm_volume=bgm_volume,
                )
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
                extra_info = (
                    f" | duração={meta['duration_seconds']}s | voz={meta.get('voice')} "
                    f"({meta.get('rate')}) | motion={meta.get('motion_style')} | bgm={meta.get('has_bgm')}"
                )
            elif "card_theme" in meta:
                extra_info = (
                    f" | tema={meta['card_theme']} | rembg={meta.get('rembg_model')} | "
                    f"sombra={meta.get('add_contact_shadow')}"
                )
            self.stdout.write(
                f" - [{asset.asset_type}] {asset.width}x{asset.height}px "
                f"({asset.file_size_bytes} bytes){extra_info}\n"
                f"   Arquivo: {file_path}\n"
                f"   URL Local: http://127.0.0.1:8000{file_url}"
            )
