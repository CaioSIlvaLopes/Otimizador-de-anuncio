"""Testes unitários rápidos e determinísticos do app media_studio (Fases 4A, 4B e Item 26 com mocks)."""
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.files.base import ContentFile
from django.test import TestCase
from PIL import Image

from apps.accounts_vault.models import ChannelChoices, MarketplaceAccount
from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
)
from apps.governance.models import DailyQuotaLog
from apps.media_studio.models import (
    MediaAsset,
    MediaAssetStatus,
    MediaAssetType,
)
from apps.media_studio.services.card_studio import (
    build_benefits_card_html,
    build_compatibility_card_html,
    build_package_card_html,
    build_specs_card_html,
)
from apps.media_studio.services.cover_studio import (
    build_synthetic_sample_image,
    build_white_bg_cover,
    refine_cutout_edges,
    save_cutout_png,
)
from apps.media_studio.services.exporter import build_proposal_kit_zip
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)
from apps.media_studio.services.video_studio import (
    build_ass_subtitles,
    render_product_video,
)
from apps.media_studio.tasks import (
    generate_proposal_images_task,
    generate_proposal_videos_task,
)
from core.celery import app as celery_app


def _make_fake_png_bytes(width: int = 1200, height: int = 1200) -> bytes:
    """Cria um PNG em memória para simular retorno do Playwright screenshot."""
    img = Image.new("RGB", (width, height), (11, 15, 25))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_fake_cutout_rgba_bytes() -> bytes:
    """Cria um PNG RGBA com objeto central opaco e bordas transparentes para simular rembg.remove."""
    img = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    for x in range(150, 450):
        for y in range(100, 500):
            img.putpixel((x, y), (30, 64, 175, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class MediaStudioPhase4ATests(TestCase):
    """Valida geração de capa 1200x1200 (sombra + bordas), 3 cards HTML (claro/escuro), vídeos e queue_media."""

    def setUp(self) -> None:
        self.account = MarketplaceAccount.objects.create(
            name="ML Estúdio Teste",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="123987",
        )
        self.listing = Listing.objects.create(
            account=self.account,
            external_id="MLB9000000001",
            sku_readonly="WD-PROC-250",
            original_title="Mini Processador Eletrico Usb 250ml",
            sold_quantity=0,
            status=ListingStatus.REVIEW,
        )
        self.snapshot = ListingSnapshot.objects.create(
            listing=self.listing,
            raw_item_json={"id": "MLB9000000001", "title": "Mini Processador"},
            raw_description_json={"plain_text": "Mini processador 250ml inox."},
            category_attributes_json=[],
            is_baseline=True,
        )
        self.proposal = OptimizationProposal.objects.create(
            listing=self.listing,
            baseline_snapshot=self.snapshot,
            extracted_facts_json={
                "product_type": "Mini Processador de Alimentos",
                "brand": "Genérica",
                "model": None,
                "material": "Aço Inox",
                "voltage": None,
                "dimensions": None,
                "included_items": ["1 Mini Processador 250ml", "1 Cabo USB"],
                "verified_features": ["3 lâminas em aço inox"],
            },
            proposed_title="Mini Processador Alimentos Elétrico USB 250ml 3 Lâminas Inox",
            proposed_description="Descrição otimizada.",
            proposed_attributes_json=[
                {
                    "id": "BRAND",
                    "name": "Marca",
                    "value_name": "Genérica",
                    "source_evidence": "Fonte",
                },
                {
                    "id": "SELLER_SKU",
                    "name": "SKU",
                    "value_name": "WD-PROC-250",
                    "source_evidence": "Não deve vazar para o card",
                },
            ],
            card_highlights_json=[
                "3 Lâminas em Aço Inox",
                "Copo Compacto de 250ml",
                "Recarregável via Cabo USB",
            ],
            video_script_json={
                "hook": "Cansado de picar alho na mão?",
                "scenes": [
                    "3 lâminas em aço inox",
                    "Recarga prática via USB",
                ],
                "cta": "Peça já o seu!",
            },
            status=ProposalStatus.PENDING_REVIEW,
        )

    def test_refine_cutout_edges_removes_weak_alpha_noise_and_preserves_opaque_core(
        self,
    ) -> None:
        """refine_cutout_edges deve zerar ruído alpha < 20 mantendo pixels opacos do produto intactos."""
        noisy = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        # Ruído fantasma de fundo com alpha=12 nas bordas
        noisy.putpixel((5, 5), (120, 120, 120, 12))
        noisy.putpixel((195, 195), (120, 120, 120, 18))
        # Produto central opaco (alpha=255) de (50, 50) a (149, 149)
        for x in range(50, 150):
            for y in range(50, 150):
                noisy.putpixel((x, y), (40, 80, 180, 255))

        refined = refine_cutout_edges(noisy)
        # Como o ruído externo (< 20) foi zerado, o crop por getbbox() resulta exatamente em 100x100
        self.assertEqual(refined.size, (100, 100))
        _, _, _, alpha_val = refined.getpixel((50, 50))
        self.assertEqual(alpha_val, 255)

    def test_build_white_bg_cover_produces_1200x1200_pure_white_corners_and_contact_shadow(
        self,
    ) -> None:
        """build_white_bg_cover deve manter cantos #FFFFFF e desenhar sombra sob a base quando add_contact_shadow=True."""
        cutout_img = refine_cutout_edges(
            Image.open(BytesIO(_make_fake_cutout_rgba_bytes())).convert("RGBA")
        )
        jpeg_with_shadow = build_white_bg_cover(
            cutout_image=cutout_img,
            canvas_size=1200,
            padding_ratio=0.08,
            add_contact_shadow=True,
        )
        jpeg_no_shadow = build_white_bg_cover(
            cutout_image=cutout_img,
            canvas_size=1200,
            padding_ratio=0.08,
            add_contact_shadow=False,
        )

        with Image.open(BytesIO(jpeg_with_shadow)) as cover_shadow, Image.open(
            BytesIO(jpeg_no_shadow)
        ) as cover_flat:
            self.assertEqual(cover_shadow.format, "JPEG")
            self.assertEqual(cover_shadow.size, (1200, 1200))
            self.assertEqual(cover_shadow.mode, "RGB")

            # Verifica que os 4 cantos são branco puro (255, 255, 255) mesmo com sombra
            for corner in ((0, 0), (1199, 0), (0, 1199), (1199, 1199)):
                self.assertEqual(cover_shadow.getpixel(corner), (255, 255, 255))
                self.assertEqual(cover_flat.getpixel(corner), (255, 255, 255))

            # Verifica que o centro contém o produto recortado
            self.assertNotEqual(cover_shadow.getpixel((600, 600)), (255, 255, 255))

            # Verifica diferença de pixels na região da base do produto (y ~ 1106) entre com e sem sombra
            base_shadow_px = cover_shadow.getpixel((600, 1108))
            base_flat_px = cover_flat.getpixel((600, 1108))
            self.assertEqual(base_flat_px, (255, 255, 255))
            self.assertNotEqual(base_shadow_px, base_flat_px)

    def test_card_templates_render_in_light_and_dark_themes_without_none_or_seller_sku(
        self,
    ) -> None:
        """Os 3 cards (benefits, specs, package) devem renderizar nos temas light e dark sem None ou SELLER_SKU."""
        cutout_img = Image.open(BytesIO(_make_fake_cutout_rgba_bytes())).convert("RGBA")
        cutout_png = save_cutout_png(cutout_img)

        for theme in ("light", "dark"):
            benefits_html = build_benefits_card_html(
                self.proposal,
                cutout_png,
                card_theme=theme,
            )
            self.assertIn(f'class="theme-{theme}"', benefits_html)
            self.assertIn("3 Lâminas em Aço Inox", benefits_html)
            self.assertIn("Copo Compacto de 250ml", benefits_html)
            self.assertIn("data:image/png;base64,", benefits_html)
            self.assertNotIn("WD-PROC-250", benefits_html)

            specs_html = build_specs_card_html(
                self.proposal,
                cutout_png,
                card_theme=theme,
            )
            self.assertIn(f'class="theme-{theme}"', specs_html)
            self.assertIn("Genérica", specs_html)
            self.assertIn("Aço Inox", specs_html)
            self.assertNotIn("None", specs_html)
            self.assertNotIn("Voltagem", specs_html)
            self.assertNotIn("Dimensões", specs_html)
            self.assertNotIn("SELLER_SKU", specs_html)
            self.assertNotIn("WD-PROC-250", specs_html)

            package_html = build_package_card_html(
                self.proposal,
                cutout_png,
                card_theme=theme,
            )
            self.assertIn(f'class="theme-{theme}"', package_html)
            self.assertIn("1 Mini Processador 250ml", package_html)
            self.assertIn("1 Cabo USB", package_html)
            self.assertNotIn("None", package_html)
            self.assertNotIn("SELLER_SKU", package_html)
            self.assertNotIn("WD-PROC-250", package_html)

    @patch("apps.media_studio.services.card_studio.sync_playwright")
    @patch("apps.media_studio.services.cover_studio.rembg.remove")
    def test_generate_images_for_proposal_creates_5_ready_assets_and_increments_media_quota(
        self,
        mock_rembg_remove: MagicMock,
        mock_sync_playwright: MagicMock,
    ) -> None:
        """generate_images_for_proposal deve criar os 5 MediaAssets READY (incluindo INFO_CARD_PACKAGE)."""
        mock_rembg_remove.return_value = _make_fake_cutout_rgba_bytes()

        mock_page = MagicMock()
        mock_page.screenshot.return_value = _make_fake_png_bytes(1200, 1200)
        mock_browser = MagicMock()
        mock_browser.new_page.return_value = mock_page
        mock_pw_ctx = MagicMock()
        mock_pw_ctx.chromium.launch.return_value = mock_browser
        mock_sync_playwright.return_value.__enter__.return_value = mock_pw_ctx

        assets = generate_images_for_proposal(
            proposal=self.proposal,
            use_sample_image=True,
            card_theme="dark",
            rembg_model="silueta",
            add_contact_shadow=True,
        )

        self.assertEqual(len(assets), 6)
        asset_types = {a.asset_type for a in assets}
        self.assertEqual(
            asset_types,
            {
                MediaAssetType.CUTOUT_PNG,
                MediaAssetType.WHITE_BG_COVER,
                MediaAssetType.INFO_CARD_BENEFITS,
                MediaAssetType.INFO_CARD_SPECS,
                MediaAssetType.INFO_CARD_PACKAGE,
                MediaAssetType.INFO_CARD_COMPATIBILITY,
            },
        )
        for asset in assets:
            self.assertEqual(asset.status, MediaAssetStatus.READY)
            self.assertGreater(asset.file_size_bytes, 0)
            self.assertEqual(asset.metadata_json.get("card_theme"), "dark")
            self.assertEqual(asset.metadata_json.get("rembg_model"), "silueta")
            if asset.asset_type != MediaAssetType.CUTOUT_PNG:
                self.assertEqual((asset.width, asset.height), (1200, 1200))

        self.proposal.refresh_from_db()
        self.assertIn("assets", self.proposal.media_assets_json)
        self.assertEqual(len(self.proposal.media_assets_json["assets"]), 6)

        quota = DailyQuotaLog.get_today()
        self.assertEqual(quota.media_jobs_run, 1)

    def test_generate_proposal_images_and_videos_tasks_are_routed_to_queue_media(
        self,
    ) -> None:
        """Garante que generate_proposal_images_task e generate_proposal_videos_task estão na queue_media."""
        self.assertEqual(generate_proposal_images_task.queue, "queue_media")
        self.assertEqual(generate_proposal_videos_task.queue, "queue_media")
        routes = celery_app.conf.task_routes
        self.assertEqual(routes["apps.media_studio.*"]["queue"], "queue_media")
        self.assertEqual(
            compute_sample := len(build_synthetic_sample_image()),
            compute_sample,
        )
        self.assertEqual(MediaAsset.objects.count(), 0)

    def test_build_ass_subtitles_headers_margins_and_auto_line_wrapping(self) -> None:
        """build_ass_subtitles deve configurar PlayResX/Y, MarginV=320 (9:16) vs 90 (1:1) e quebra com \\N."""
        long_sentence = (
            "Mini processador elétrico recarregável via USB com três lâminas em aço inox"
        )
        ass_9_16 = build_ass_subtitles(
            segments=[long_sentence],
            total_duration=6.0,
            aspect_ratio="9:16",
        )
        self.assertIn("[Script Info]", ass_9_16)
        self.assertIn("PlayResX: 1080", ass_9_16)
        self.assertIn("PlayResY: 1920", ass_9_16)
        self.assertIn(",60,60,320,1", ass_9_16)
        self.assertIn("\\N", ass_9_16)

        ass_1_1 = build_ass_subtitles(
            segments=[long_sentence],
            total_duration=6.0,
            aspect_ratio="1:1",
        )
        self.assertIn("PlayResX: 1080", ass_1_1)
        self.assertIn("PlayResY: 1080", ass_1_1)
        self.assertIn(",60,60,90,1", ass_1_1)
        self.assertIn("\\N", ass_1_1)

    @patch("apps.media_studio.services.video_studio.resolve_ffmpeg_binary", return_value="ffmpeg")
    @patch("apps.media_studio.services.video_studio.subprocess.run")
    def test_render_product_video_builds_ffmpeg_commands_with_zoompan_xfade_ass_and_bgm_amix(
        self,
        mock_subprocess_run: MagicMock,
        _mock_ffmpeg_bin: MagicMock,
    ) -> None:
        """Valida filtergraph FFmpeg contendo zoompan, xfade, ass=subs.ass relativo (cwd) e -stream_loop -1 + amix."""
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_subprocess_run.return_value = mock_proc

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            slide_1 = tmp_path / "source_card_1.png"
            slide_2 = tmp_path / "source_card_2.png"
            slide_1.write_bytes(_make_fake_png_bytes(1200, 1200))
            slide_2.write_bytes(_make_fake_png_bytes(1200, 1200))

            ass_path = tmp_path / "custom.ass"
            build_ass_subtitles(
                segments=["Cena 1 com zoom", "Cena 2 com crossfade"],
                total_duration=9.0,
                aspect_ratio="9:16",
                output_path=ass_path,
            )

            narr_path = tmp_path / "voice.mp3"
            narr_path.write_bytes(b"ID3fakevoice")
            bgm_file = tmp_path / "music.mp3"
            bgm_file.write_bytes(b"ID3fakemusic")

            out_9_16 = tmp_path / "video_9_16.mp4"
            res_9_16 = render_product_video(
                image_paths=[slide_1, slide_2],
                audio_path=narr_path,
                subtitle_path=ass_path,
                aspect_ratio="9:16",
                output_path=out_9_16,
                total_duration=9.0,
                motion_style="ken_burns",
                bgm_path=bgm_file,
                bgm_volume=0.12,
            )
            self.assertEqual((res_9_16["width"], res_9_16["height"]), (1080, 1920))
            self.assertTrue(res_9_16["has_bgm"])

            call_9_16 = mock_subprocess_run.call_args_list[0]
            cmd_9_16_str = " ".join(call_9_16.args[0])
            self.assertIn("1080:1920", cmd_9_16_str)
            self.assertIn("zoompan=", cmd_9_16_str)
            self.assertIn("xfade=transition=fade", cmd_9_16_str)
            self.assertIn("ass=subs.ass", cmd_9_16_str)
            self.assertIn("-stream_loop -1", cmd_9_16_str)
            self.assertIn("amix=inputs=2", cmd_9_16_str)
            self.assertIn("libx264", cmd_9_16_str)
            self.assertIn("yuv420p", cmd_9_16_str)
            self.assertIn("+faststart", cmd_9_16_str)
            self.assertIsNotNone(call_9_16.kwargs.get("cwd"))

            out_1_1 = tmp_path / "video_1_1.mp4"
            res_1_1 = render_product_video(
                image_paths=[slide_1, slide_2],
                audio_path=None,
                subtitle_path=ass_path,
                aspect_ratio="1:1",
                output_path=out_1_1,
                total_duration=9.0,
                motion_style="ken_burns",
            )
            self.assertEqual((res_1_1["width"], res_1_1["height"]), (1080, 1080))
            call_1_1 = mock_subprocess_run.call_args_list[1]
            cmd_1_1_str = " ".join(call_1_1.args[0])
            self.assertIn("1080:1080", cmd_1_1_str)
            self.assertIn("zoompan=", cmd_1_1_str)
            self.assertIn("xfade=transition=fade", cmd_1_1_str)
            self.assertIn("ass=subs.ass", cmd_1_1_str)

    @patch("apps.media_studio.services.pipeline.render_product_video")
    @patch("apps.media_studio.services.pipeline.synthesize_narration_and_subtitles")
    def test_generate_videos_for_proposal_creates_9_16_and_1_1_assets_and_increments_quota(
        self,
        mock_synth_tts: MagicMock,
        mock_render_video: MagicMock,
    ) -> None:
        """generate_videos_for_proposal deve criar VIDEO_VERTICAL_9_16 e VIDEO_SQUARE_1_1 e atualizar cota."""
        cover_asset = MediaAsset.objects.create(
            proposal=self.proposal,
            asset_type=MediaAssetType.WHITE_BG_COVER,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
            file_size_bytes=1024,
        )
        cover_asset.file.save(
            "test_cover_for_video.png",
            ContentFile(_make_fake_png_bytes(1200, 1200)),
            save=True,
        )

        mock_synth_tts.return_value = (None, None, 10.5)

        def _fake_render(**kwargs):
            out_path: Path = kwargs["output_path"]
            out_path.write_bytes(b"\x00\x00\x00\x18ftypmp42fakevideo")
            aspect = kwargs["aspect_ratio"]
            w, h = (1080, 1920) if aspect == "9:16" else (1080, 1080)
            return {
                "aspect_ratio": aspect,
                "width": w,
                "height": h,
                "duration_seconds": 10.5,
                "has_audio": False,
                "output_path": str(out_path),
            }

        mock_render_video.side_effect = _fake_render

        videos = generate_videos_for_proposal(self.proposal)
        self.assertEqual(len(videos), 2)
        video_types = {v.asset_type for v in videos}
        self.assertEqual(
            video_types,
            {
                MediaAssetType.VIDEO_VERTICAL_9_16,
                MediaAssetType.VIDEO_SQUARE_1_1,
            },
        )

        v_9_16 = MediaAsset.objects.get(
            proposal=self.proposal,
            asset_type=MediaAssetType.VIDEO_VERTICAL_9_16,
        )
        v_1_1 = MediaAsset.objects.get(
            proposal=self.proposal,
            asset_type=MediaAssetType.VIDEO_SQUARE_1_1,
        )
        self.assertEqual((v_9_16.width, v_9_16.height), (1080, 1920))
        self.assertEqual((v_1_1.width, v_1_1.height), (1080, 1080))

        self.proposal.refresh_from_db()
        self.assertEqual(len(self.proposal.media_assets_json["assets"]), 3)

        quota = DailyQuotaLog.get_today()
        self.assertEqual(quota.media_jobs_run, 1)

    def test_build_proposal_kit_zip_exports_copy_readme_and_ready_media_without_seller_sku(
        self,
    ) -> None:
        """Item 30: build_proposal_kit_zip deve gerar .ZIP em memória com copy, README e mídias sem vazar SELLER_SKU."""
        import zipfile

        cover = MediaAsset.objects.create(
            proposal=self.proposal,
            asset_type=MediaAssetType.WHITE_BG_COVER,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
            file_size_bytes=512,
        )
        cover.file.save(
            "capa_kit.jpg",
            ContentFile(b"\xff\xd8\xff\xe0fakejpegcover"),
            save=True,
        )

        card_b = MediaAsset.objects.create(
            proposal=self.proposal,
            asset_type=MediaAssetType.INFO_CARD_BENEFITS,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
            file_size_bytes=512,
        )
        card_b.file.save(
            "card_benefits_kit.png",
            ContentFile(_make_fake_png_bytes(100, 100)),
            save=True,
        )

        card_compat = MediaAsset.objects.create(
            proposal=self.proposal,
            asset_type=MediaAssetType.INFO_CARD_COMPATIBILITY,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
            file_size_bytes=512,
        )
        card_compat.file.save(
            "card_compat_kit.png",
            ContentFile(_make_fake_png_bytes(100, 100)),
            save=True,
        )

        vid_9_16 = MediaAsset.objects.create(
            proposal=self.proposal,
            asset_type=MediaAssetType.VIDEO_VERTICAL_9_16,
            status=MediaAssetStatus.READY,
            width=1080,
            height=1920,
            file_size_bytes=1024,
        )
        vid_9_16.file.save(
            "vid_9_16_kit.mp4",
            ContentFile(b"fakemp4content"),
            save=True,
        )

        zip_bytes, zip_filename = build_proposal_kit_zip(self.proposal)
        self.assertEqual(
            zip_filename,
            f"kit_MLB9000000001_proposta_{self.proposal.pk}.zip",
        )
        self.assertGreater(len(zip_bytes), 100)

        with zipfile.ZipFile(BytesIO(zip_bytes), mode="r") as zf:
            names = set(zf.namelist())
            self.assertIn("00_copy_e_ficha.txt", names)
            self.assertIn("README_ORDEM_ENVIO.txt", names)
            self.assertIn("01_capa_fundo_branco_1200x1200.jpg", names)
            self.assertIn("02_card_beneficios_1200x1200.png", names)
            self.assertIn("05_card_compatibilidade_1200x1200.png", names)
            self.assertIn("06_video_9_16_ml_tiktok.mp4", names)

            copy_txt = zf.read("00_copy_e_ficha.txt").decode("utf-8")
            self.assertIn(self.proposal.proposed_title, copy_txt)
            self.assertIn("Genérica", copy_txt)
            self.assertIn("3 Lâminas em Aço Inox", copy_txt)
            self.assertNotIn("SELLER_SKU", copy_txt)
            self.assertNotIn("WD-PROC-250", copy_txt)

            readme_txt = zf.read("README_ORDEM_ENVIO.txt").decode("utf-8")
            self.assertIn("01_capa_fundo_branco_1200x1200.jpg", readme_txt)
            self.assertIn("WeDrop", readme_txt)

    @patch("apps.media_studio.services.card_studio.sync_playwright")
    @patch("apps.media_studio.services.cover_studio.rembg.remove")
    def test_slot_image_map_rembg_cache_per_unique_photo_and_compatibility_card_mp072_themes(
        self,
        mock_rembg_remove: MagicMock,
        mock_sync_playwright: MagicMock,
    ) -> None:
        """Item 32: valida temas mp072_light/mp072_dark, tagline nos cards e cache rembg por foto única em slot_image_map."""
        self.account.card_palette = "mp072_dark"
        self.account.brand_tagline = "Envio Rápido • Garantia de Qualidade"
        self.account.save()

        self.proposal.extracted_facts_json = {
            **self.proposal.extracted_facts_json,
            "compatibility": [
                "Alho, cebola e ervas frescas",
                "Recarga em qualquer porta USB 5V",
            ],
        }
        self.proposal.save()

        cutout_img = Image.open(BytesIO(_make_fake_cutout_rgba_bytes())).convert("RGBA")
        cutout_png = save_cutout_png(cutout_img)

        for mp_theme in ("mp072_light", "mp072_dark"):
            compat_html = build_compatibility_card_html(
                self.proposal,
                cutout_png,
                card_theme=mp_theme,
            )
            self.assertIn(f'class="theme-{mp_theme}"', compat_html)
            self.assertIn("Alho, cebola e ervas frescas", compat_html)
            self.assertIn("Envio Rápido • Garantia de Qualidade", compat_html)
            self.assertNotIn("SELLER_SKU", compat_html)
            self.assertNotIn("WD-PROC-250", compat_html)
            self.assertNotIn("None", compat_html)

        # Testa cache em memória de rembg: 4 peças usam photo_a e 1 peça (PACKAGE) usa photo_b -> rembg roda só 2 vezes!
        mock_rembg_remove.return_value = _make_fake_cutout_rgba_bytes()
        mock_page = MagicMock()
        mock_page.screenshot.return_value = _make_fake_png_bytes(1200, 1200)
        mock_browser = MagicMock()
        mock_browser.new_page.return_value = mock_page
        mock_pw_ctx = MagicMock()
        mock_pw_ctx.chromium.launch.return_value = mock_browser
        mock_sync_playwright.return_value.__enter__.return_value = mock_pw_ctx

        with tempfile.TemporaryDirectory() as tmp_dir:
            photo_a = Path(tmp_dir) / "angulo_frente.png"
            photo_b = Path(tmp_dir) / "angulo_embalagem.png"
            photo_a.write_bytes(_make_fake_png_bytes(500, 500))
            photo_b.write_bytes(_make_fake_png_bytes(500, 500))

            assets = generate_images_for_proposal(
                proposal=self.proposal,
                source_image_path=str(photo_a),
                card_theme=None,  # Deve herdar self.account.card_palette ("mp072_dark")
                slot_image_map={
                    MediaAssetType.WHITE_BG_COVER: str(photo_a),
                    MediaAssetType.INFO_CARD_BENEFITS: str(photo_a),
                    MediaAssetType.INFO_CARD_SPECS: str(photo_a),
                    MediaAssetType.INFO_CARD_PACKAGE: str(photo_b),
                    MediaAssetType.INFO_CARD_COMPATIBILITY: str(photo_a),
                },
            )
            self.assertEqual(len(assets), 6)
            self.assertEqual(mock_rembg_remove.call_count, 2)
            for asset in assets:
                self.assertEqual(
                    asset.metadata_json.get("card_theme"),
                    "mp072_dark",
                )
