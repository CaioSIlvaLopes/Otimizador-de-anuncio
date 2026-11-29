"""Testes unitários do app governance (PromptConfig, DailyQuotaLog e Painel Operacional Zero-Terminal /dashboard/)."""
from io import BytesIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.accounts_vault.models import ChannelChoices, MarketplaceAccount
from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
)

from .models import (
    AgentNameChoices,
    DailyQuotaLog,
    PromptChannelChoices,
    PromptConfig,
)
from .services.diff import build_word_diff


def _build_in_memory_jpeg(name: str = "produto_teste.jpg") -> SimpleUploadedFile:
    """Gera um arquivo JPEG válido em memória via Pillow para testes de upload."""
    img = Image.new("RGB", (400, 400), (30, 64, 175))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return SimpleUploadedFile(
        name=name,
        content=buf.getvalue(),
        content_type="image/jpeg",
    )


class GovernanceTests(TestCase):
    """Valida fallback de PromptConfig, cota diária e fluxos Zero-Terminal do Dashboard."""

    def test_prompt_config_get_active_channel_fallback_to_all(self) -> None:
        """Deve buscar primeiro o prompt específico do canal e fazer fallback para ALL."""
        all_prompt = PromptConfig.objects.create(
            agent_name=AgentNameChoices.SEO_COPY,
            channel=PromptChannelChoices.ALL,
            version=1,
            system_prompt="Prompt genérico ALL",
            is_active=True,
        )

        resolved_fallback = PromptConfig.get_active(
            AgentNameChoices.SEO_COPY,
            PromptChannelChoices.SHOPEE,
        )
        self.assertEqual(resolved_fallback, all_prompt)

        ml_prompt = PromptConfig.objects.create(
            agent_name=AgentNameChoices.SEO_COPY,
            channel=PromptChannelChoices.MERCADO_LIVRE,
            version=1,
            system_prompt="Prompt específico Mercado Livre",
            is_active=True,
        )
        resolved_ml = PromptConfig.get_active(
            AgentNameChoices.SEO_COPY,
            PromptChannelChoices.MERCADO_LIVRE,
        )
        self.assertEqual(resolved_ml, ml_prompt)

    def test_seed_default_prompts_command_is_idempotent(self) -> None:
        """Rodar seed_default_prompts duas vezes deve manter exatamente os 4 prompts padrão."""
        call_command("seed_default_prompts")
        self.assertEqual(PromptConfig.objects.count(), 4)

        call_command("seed_default_prompts")
        self.assertEqual(PromptConfig.objects.count(), 4)

        seo_ml = PromptConfig.get_active(
            AgentNameChoices.SEO_COPY,
            PromptChannelChoices.MERCADO_LIVRE,
        )
        self.assertIsNotNone(seo_ml)
        self.assertIn("frete grátis", seo_ml.forbidden_terms)

    @override_settings(DAILY_LLM_TOKEN_LIMIT=1000)
    def test_daily_quota_log_atomic_recording_and_budget_check(self) -> None:
        """Valida incremento atômico de tokens e bloqueio ao atingir DAILY_LLM_TOKEN_LIMIT."""
        quota = DailyQuotaLog.get_today()
        self.assertTrue(quota.has_llm_budget())
        self.assertEqual(quota.total_llm_tokens, 0)

        quota.record_llm_usage(input_tokens=400, output_tokens=300)
        self.assertEqual(quota.total_llm_tokens, 700)
        self.assertEqual(quota.llm_calls_count, 1)
        self.assertTrue(quota.has_llm_budget())

        quota.record_llm_usage(input_tokens=200, output_tokens=100)
        self.assertEqual(quota.total_llm_tokens, 1000)
        self.assertEqual(quota.llm_calls_count, 2)
        self.assertFalse(quota.has_llm_budget())

    def test_custom_dashboard_login_redirect_and_authentication(self) -> None:
        """Usuário não autenticado deve ser redirecionado para /dashboard/login/ (não /admin/login/)."""
        queue_url = reverse("dashboard:queue")
        anon_res = self.client.get(queue_url)
        self.assertEqual(anon_res.status_code, 302)
        self.assertTrue(anon_res["Location"].startswith("/dashboard/login/"))
        self.assertNotIn("/admin/login/", anon_res["Location"])

        User = get_user_model()
        User.objects.create_superuser(
            username="operador_zero",
            email="zero@example.com",
            password="password123",
        )

        login_res = self.client.post(
            reverse("dashboard:login"),
            {
                "username": "operador_zero",
                "password": "password123",
                "next": queue_url,
            },
        )
        self.assertEqual(login_res.status_code, 302)
        self.assertEqual(login_res["Location"], queue_url)

    def test_dashboard_views_require_staff_and_handle_review_and_dry_run(self) -> None:
        """Views /dashboard/ e /dashboard/proposals/<id>/ devem exigir staff, salvar edição e rodar Dry-Run."""
        account = MarketplaceAccount.objects.create(
            name="ML Dashboard Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="554433",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB9000001",
            sku_readonly="WD-PROC-250",
            original_title="Mini Processador Eletrico Usb 250ml",
            sold_quantity=0,
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB9000001",
                "title": "Mini Processador Eletrico Usb 250ml",
                "attributes": [{"id": "BRAND", "name": "Marca", "value_name": "Genérica"}],
            },
            raw_description_json={"plain_text": "Descrição original curta."},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Mini Processador Alimentos Elétrico USB 250ml Inox",
            proposed_description="Descrição proposta completa.",
            proposed_attributes_json=[
                {
                    "id": "BRAND",
                    "name": "Marca",
                    "value_name": "Genérica",
                    "source_evidence": "Fonte",
                }
            ],
            confidence_score=92,
            status=ProposalStatus.PENDING_REVIEW,
        )

        queue_url = reverse("dashboard:queue")
        detail_url = reverse("dashboard:proposal_detail", args=[proposal.pk])

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="revisor_staff",
            email="staff@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        queue_res = self.client.get(queue_url)
        self.assertEqual(queue_res.status_code, 200)
        self.assertContains(queue_res, "MLB9000001")
        self.assertContains(queue_res, "WD-PROC-250")

        detail_res = self.client.get(detail_url)
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Mini Processador Eletrico Usb 250ml")
        self.assertContains(detail_res, "Mini Processador Alimentos Elétrico USB 250ml Inox")

        # POST Dry-Run
        dry_res = self.client.post(
            detail_url,
            {
                "action": "dry_run",
                "proposed_title": "Mini Processador Triturador USB 250ml 3 Lâminas Inox",
                "proposed_description": "Descrição editada para Dry-Run.",
                "attr_id": ["BRAND"],
                "attr_name": ["Marca"],
                "attr_value": ["Genérica"],
                "attr_evidence": ["Fonte"],
            },
        )
        self.assertEqual(dry_res.status_code, 200)
        self.assertContains(dry_res, "Simulação Dry-Run")
        self.assertContains(dry_res, "Mini Processador Triturador USB 250ml 3 Lâminas Inox")

        # POST Salvar e Aprovar
        approve_res = self.client.post(
            detail_url,
            {
                "action": "save_approve",
                "proposed_title": "Mini Processador Triturador USB 250ml 3 Lâminas Inox",
                "proposed_description": "Descrição aprovada final.",
                "attr_id": ["BRAND"],
                "attr_name": ["Marca"],
                "attr_value": ["Genérica"],
                "attr_evidence": ["Fonte"],
            },
        )
        self.assertEqual(approve_res.status_code, 302)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, ProposalStatus.APPROVED)
        self.assertEqual(
            proposal.proposed_title,
            "Mini Processador Triturador USB 250ml 3 Lâminas Inox",
        )

        # Quando existem vídeos prontos, a tela renderiza <video controls
        from django.core.files.base import ContentFile
        from apps.media_studio.models import MediaAsset, MediaAssetStatus, MediaAssetType

        vid = MediaAsset.objects.create(
            proposal=proposal,
            asset_type=MediaAssetType.VIDEO_VERTICAL_9_16,
            status=MediaAssetStatus.READY,
            width=1080,
            height=1920,
            metadata_json={"duration_seconds": 10.5, "aspect_ratio": "9:16"},
        )
        vid.file.save("promo_9_16.mp4", ContentFile(b"fakemp4"), save=True)

        detail_with_video = self.client.get(detail_url)
        self.assertEqual(detail_with_video.status_code, 200)
        self.assertContains(detail_with_video, "<video")
        self.assertContains(detail_with_video, "promo_9_16")

    def test_catalog_list_search_filter_and_create_new_product_with_image(self) -> None:
        """Valida listagem/busca em /dashboard/catalog/ e criação de produto com foto real em /dashboard/catalog/new/."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="catalog_operator",
            email="cat@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Loja Catálogo",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="102030",
        )

        uploaded_photo = _build_in_memory_jpeg("marmiteira_real.jpg")
        create_res = self.client.post(
            reverse("dashboard:catalog_new"),
            {
                "account_id": str(account.pk),
                "external_id": "MLB_TEST_MARMITA_01",
                "sku_readonly": "WD-MARMITA-01",
                "sold_quantity": "2",
                "original_title": "Marmiteira Eletrica Termica Bivolt Preta",
                "original_description": "Marmiteira elétrica bivolt com divisória.",
                "source_image": uploaded_photo,
            },
        )
        self.assertEqual(create_res.status_code, 302)

        listing = Listing.objects.get(external_id="MLB_TEST_MARMITA_01")
        self.assertEqual(listing.sku_readonly, "WD-MARMITA-01")
        self.assertEqual(listing.sold_quantity, 2)
        baseline = listing.snapshots.filter(is_baseline=True).first()
        self.assertIsNotNone(baseline)
        self.assertIn("local_source_image_path", baseline.raw_item_json)

        # Busca em /dashboard/catalog/?q=WD-MARMITA-01
        list_res = self.client.get(
            f"{reverse('dashboard:catalog_list')}?q=WD-MARMITA-01&status={ListingStatus.DETECTED}"
        )
        self.assertEqual(list_res.status_code, 200)
        self.assertContains(list_res, "MLB_TEST_MARMITA_01")
        self.assertContains(list_res, "Marmiteira Eletrica Termica Bivolt Preta")

    def test_proposal_save_draft_updates_highlights_and_video_script_without_approving(
        self,
    ) -> None:
        """action='save_draft' deve atualizar card_highlights_json e video_script_json mantendo PENDING_REVIEW."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="draft_editor",
            email="draft@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Draft Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="778899",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB_DRAFT_01",
            original_title="Produto Rascunho",
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_DRAFT_01", "title": "Produto Rascunho"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Título Inicial",
            proposed_description="Descrição Inicial",
            status=ProposalStatus.PENDING_REVIEW,
        )

        detail_url = reverse("dashboard:proposal_detail", args=[proposal.pk])
        draft_res = self.client.post(
            detail_url,
            {
                "action": "save_draft",
                "proposed_title": "Título Rascunho Atualizado",
                "proposed_description": "Descrição Rascunho Atualizada",
                "card_highlight": [
                    "Destaque 1 Editado",
                    "Destaque 2 Editado",
                    "",
                    "Destaque 4 Editado",
                ],
                "video_hook": "Novo Hook Editado",
                "video_scenes": "Cena A\nCena B",
                "video_cta": "Novo CTA Editado",
            },
        )
        self.assertEqual(draft_res.status_code, 302)

        proposal.refresh_from_db()
        self.assertEqual(proposal.status, ProposalStatus.PENDING_REVIEW)
        self.assertEqual(
            proposal.card_highlights_json,
            ["Destaque 1 Editado", "Destaque 2 Editado", "Destaque 4 Editado"],
        )
        self.assertEqual(proposal.video_script_json["hook"], "Novo Hook Editado")
        self.assertEqual(proposal.video_script_json["scenes"], ["Cena A", "Cena B"])
        self.assertEqual(proposal.video_script_json["cta"], "Novo CTA Editado")

    @patch("apps.governance.views.generate_images_for_proposal")
    def test_proposal_generate_images_endpoint_uploads_photo_and_redirects(
        self,
        mock_gen_images: MagicMock,
    ) -> None:
        """POST /dashboard/proposals/<id>/generate-images/ deve processar upload e chamar generate_images_for_proposal."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="studio_operator",
            email="studio@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Studio Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="445566",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB_STUDIO_01",
            original_title="Produto Estúdio Web",
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_STUDIO_01", "title": "Produto Estúdio Web"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Título Estúdio Web",
            proposed_description="Descrição Estúdio Web",
            status=ProposalStatus.PENDING_REVIEW,
        )

        mock_gen_images.return_value = [MagicMock(), MagicMock(), MagicMock(), MagicMock()]
        photo = _build_in_memory_jpeg("foto_upload_painel.jpg")

        gen_url = reverse("dashboard:proposal_generate_images", args=[proposal.pk])
        res = self.client.post(
            gen_url,
            {
                "proposed_title": "Título Estúdio Web",
                "proposed_description": "Descrição Estúdio Web",
                "card_highlight": ["Benefício Web 1", "Benefício Web 2"],
                "card_theme": "dark",
                "rembg_model": "silueta",
                "shadow_form_present": "1",
                "add_contact_shadow": "1",
                "source_image": photo,
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Capa Fundo Branco 1200x1200 e 4 Cards Informativos")
        mock_gen_images.assert_called_once()
        called_kwargs = mock_gen_images.call_args.kwargs
        self.assertIsNotNone(called_kwargs["source_image_path"])
        self.assertEqual(called_kwargs["card_theme"], "dark")
        self.assertEqual(called_kwargs["rembg_model"], "silueta")
        self.assertTrue(called_kwargs["add_contact_shadow"])

    @patch("apps.governance.views.generate_videos_for_proposal")
    def test_proposal_generate_videos_endpoint_passes_voice_rate_motion_and_bgm(
        self,
        mock_gen_videos: MagicMock,
    ) -> None:
        """POST /dashboard/proposals/<id>/generate-videos/ deve repassar voice, rate, motion_style e BGM."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="video_operator",
            email="video@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Video Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="1122",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB_VIDEO_01",
            original_title="Produto Vídeo Web",
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_VIDEO_01", "title": "Produto Vídeo Web"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Título Vídeo Web",
            proposed_description="Descrição Vídeo Web",
            status=ProposalStatus.PENDING_REVIEW,
        )

        mock_gen_videos.return_value = [MagicMock(), MagicMock()]
        fake_bgm = SimpleUploadedFile(
            name="trilha_fundo.mp3",
            content=b"ID3fakemp3content",
            content_type="audio/mpeg",
        )

        vid_url = reverse("dashboard:proposal_generate_videos", args=[proposal.pk])
        res = self.client.post(
            vid_url,
            {
                "voice": "pt-BR-AntonioNeural",
                "rate": "+15%",
                "motion_style": "ken_burns",
                "bgm_volume": "0.18",
                "bgm_file": fake_bgm,
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "gerados com sucesso")
        mock_gen_videos.assert_called_once()
        called_kwargs = mock_gen_videos.call_args.kwargs
        self.assertEqual(called_kwargs["voice"], "pt-BR-AntonioNeural")
        self.assertEqual(called_kwargs["rate"], "+15%")
        self.assertEqual(called_kwargs["motion_style"], "ken_burns")
        self.assertAlmostEqual(called_kwargs["bgm_volume"], 0.18)
        self.assertIsNotNone(called_kwargs["bgm_path"])

    @override_settings(FERNET_KEY="Y2hhdmUtZmVybmV0LWRlLXRlc3RlLTMyLWJ5dGVzLXY=")
    def test_zero_admin_accounts_crud_breaker_reset_and_token_secrecy(self) -> None:
        """/dashboard/accounts/ deve criar/editar conta, resetar breaker e nunca vazar tokens no HTML."""
        from cryptography.fernet import Fernet

        valid_fernet = Fernet.generate_key().decode("utf-8")
        with override_settings(FERNET_KEY=valid_fernet):
            User = get_user_model()
            staff_user = User.objects.create_superuser(
                username="acc_operator",
                email="acc@example.com",
                password="password123",
            )
            self.client.force_login(staff_user)

            # 1. Criar nova conta via POST
            create_res = self.client.post(
                reverse("dashboard:account_create"),
                {
                    "name": "ML Loja Zero-Admin",
                    "channel": ChannelChoices.MERCADO_LIVRE,
                    "max_daily_patches": "45",
                },
            )
            self.assertEqual(create_res.status_code, 302)
            acc = MarketplaceAccount.objects.get(name="ML Loja Zero-Admin")
            self.assertEqual(acc.max_daily_patches, 45)

            # Define tokens secretos e simula circuit-breaker aberto
            secret_access = "APP_USR_ULTRA_SECRET_ACCESS_TOKEN_99999"
            secret_refresh = "TG_ULTRA_SECRET_REFRESH_TOKEN_88888"
            acc.set_tokens(
                access_token=secret_access,
                refresh_token=secret_refresh,
                expires_in_seconds=21600,
            )
            acc.record_api_error("Erro HTTP 503 simulado")
            acc.record_api_error("Erro HTTP 503 simulado")
            acc.record_api_error("Erro HTTP 503 simulado")
            acc.refresh_from_db()
            self.assertTrue(acc.is_paused_by_circuit_breaker)
            self.assertEqual(acc.consecutive_errors, 3)

            # 2. Listagem nunca deve expor os tokens descriptografados ou criptografados
            list_res = self.client.get(reverse("dashboard:accounts_list"))
            self.assertEqual(list_res.status_code, 200)
            self.assertContains(list_res, "ML Loja Zero-Admin")
            self.assertContains(list_res, "Circuit-Breaker ABERTO")
            self.assertNotContains(list_res, secret_access)
            self.assertNotContains(list_res, secret_refresh)
            self.assertNotContains(list_res, acc.encrypted_access_token)

            # 3. Atualizar max_daily_patches
            upd_res = self.client.post(
                reverse("dashboard:account_update", args=[acc.pk]),
                {
                    "name": "ML Loja Zero-Admin Editada",
                    "max_daily_patches": "80",
                    "is_active": "1",
                },
            )
            self.assertEqual(upd_res.status_code, 302)
            acc.refresh_from_db()
            self.assertEqual(acc.name, "ML Loja Zero-Admin Editada")
            self.assertEqual(acc.max_daily_patches, 80)

            # 4. Resetar Circuit-Breaker
            reset_res = self.client.post(
                reverse("dashboard:account_reset_breaker", args=[acc.pk])
            )
            self.assertEqual(reset_res.status_code, 302)
            acc.refresh_from_db()
            self.assertEqual(acc.consecutive_errors, 0)
            self.assertFalse(acc.is_paused_by_circuit_breaker)
            self.assertEqual(acc.last_error_message, "")

    @patch("apps.governance.views.sync_account_listings")
    def test_zero_admin_account_run_watcher_endpoint(
        self,
        mock_sync_watcher: MagicMock,
    ) -> None:
        """POST /dashboard/accounts/<id>/run-watcher/ deve disparar sync_account_listings e exibir feedback."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="watcher_op",
            email="watcher@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Watcher Manual",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="SELLER_777",
        )
        mock_sync_watcher.return_value = {
            "detected": 3,
            "updated_existing": 2,
            "skipped": 0,
            "errors": [],
        }

        res = self.client.post(
            reverse("dashboard:account_run_watcher", args=[acc.pk]),
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "3 anúncio(s) novo(s) capturado(s)")
        mock_sync_watcher.assert_called_once_with(account=acc, limit=10)

    def test_zero_admin_prompts_crud_clone_version_and_toggle(self) -> None:
        """/dashboard/prompts/ deve converter forbidden_terms linha a linha para JSON, clonar v+1 e alternar ativo."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="prompt_op",
            email="prompt@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        create_res = self.client.post(
            reverse("dashboard:prompt_new"),
            {
                "agent_name": AgentNameChoices.SEO_COPY,
                "channel": PromptChannelChoices.MERCADO_LIVRE,
                "version": "1",
                "is_active": "1",
                "system_prompt": "Instruções SEO v1",
                "forbidden_terms_text": "frete grátis\n\n  promoção  \nFRETE GRÁTIS\nwhatsapp\n",
            },
        )
        self.assertEqual(create_res.status_code, 302)
        p_v1 = PromptConfig.objects.get(
            agent_name=AgentNameChoices.SEO_COPY,
            channel=PromptChannelChoices.MERCADO_LIVRE,
            version=1,
        )
        self.assertEqual(
            p_v1.forbidden_terms,
            ["frete grátis", "promoção", "whatsapp"],
        )

        # Clonar versão (deve criar v2)
        clone_res = self.client.post(
            reverse("dashboard:prompt_clone", args=[p_v1.pk])
        )
        self.assertEqual(clone_res.status_code, 302)
        p_v2 = PromptConfig.objects.get(
            agent_name=AgentNameChoices.SEO_COPY,
            channel=PromptChannelChoices.MERCADO_LIVRE,
            version=2,
        )
        self.assertEqual(p_v2.system_prompt, "Instruções SEO v1")
        self.assertTrue(p_v2.is_active)

        # Toggle ativo/inativo
        toggle_res = self.client.post(
            reverse("dashboard:prompt_toggle", args=[p_v2.pk])
        )
        self.assertEqual(toggle_res.status_code, 302)
        p_v2.refresh_from_db()
        self.assertFalse(p_v2.is_active)

    @override_settings(
        GEMINI_API_KEY="AIzaSy_SUPER_SECRET_GEMINI_KEY_NEVER_LEAK",
        FERNET_KEY="FERNET_SUPER_SECRET_KEY_NEVER_LEAK_12345",
        DAILY_LLM_TOKEN_LIMIT=100000,
    )
    def test_zero_admin_quotas_dashboard_displays_kpis_failures_and_hides_secrets(
        self,
    ) -> None:
        """/dashboard/quotas/ deve exibir consumo, falhas recentes e jamais expor GEMINI_API_KEY ou FERNET_KEY."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="quota_op",
            email="quota@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        today_log = DailyQuotaLog.get_today()
        today_log.record_llm_usage(input_tokens=12000, output_tokens=3000)
        today_log.record_media_job(count=2)

        acc = MarketplaceAccount.objects.create(
            name="ML Falha Teste",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="999",
        )
        failed_listing = Listing.objects.create(
            account=acc,
            external_id="MLB_FAIL_999",
            original_title="Anúncio Com Falha",
            status=ListingStatus.FAILED,
        )
        snap = ListingSnapshot.objects.create(
            listing=failed_listing,
            raw_item_json={"id": "MLB_FAIL_999"},
            raw_description_json={},
            category_attributes_json=[],
            is_baseline=True,
        )
        OptimizationProposal.objects.create(
            listing=failed_listing,
            baseline_snapshot=snap,
            proposed_title="Título Falhou",
            proposed_description="",
            status=ProposalStatus.FAILED,
            error_message="Timeout simulado na API Gemini",
        )

        res = self.client.get(reverse("dashboard:quotas_dashboard"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "15000")
        self.assertContains(res, "MLB_FAIL_999")
        self.assertContains(res, "Timeout simulado na API Gemini")
        self.assertNotContains(res, "AIzaSy_SUPER_SECRET_GEMINI_KEY_NEVER_LEAK")
        self.assertNotContains(res, "FERNET_SUPER_SECRET_KEY_NEVER_LEAK_12345")

    def test_seed_default_prompts_upgrade_v2_cli_and_web_endpoint_idempotency(
        self,
    ) -> None:
        """Item 28: seed_default_prompts --upgrade-v2 e POST /dashboard/prompts/upgrade-v2/ ativam v2 e preservam v1."""
        call_command("seed_default_prompts")
        self.assertEqual(PromptConfig.objects.filter(version=1, is_active=True).count(), 4)

        # 1. Upgrade via CLI
        call_command("seed_default_prompts", upgrade_v2=True)
        self.assertEqual(PromptConfig.objects.filter(version=2, is_active=True).count(), 4)
        self.assertEqual(PromptConfig.objects.filter(version=1, is_active=False).count(), 4)
        self.assertEqual(PromptConfig.objects.count(), 8)

        # 2. Upgrade via endpoint web (idempotente: não deve duplicar v2)
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="v2_upgrader",
            email="v2@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        res = self.client.post(
            reverse("dashboard:prompts_upgrade_v2"),
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Prompts Calibrados (v2) aplicados com sucesso")
        self.assertEqual(PromptConfig.objects.count(), 8)
        self.assertEqual(PromptConfig.objects.filter(version=2, is_active=True).count(), 4)
        self.assertEqual(PromptConfig.objects.filter(version=1, is_active=False).count(), 4)

        active_seo = PromptConfig.get_active(
            AgentNameChoices.SEO_COPY,
            PromptChannelChoices.MERCADO_LIVRE,
        )
        self.assertIsNotNone(active_seo)
        self.assertEqual(active_seo.version, 2)
        self.assertIn("FÓRMULA OBRIGATÓRIA DE TÍTULO", active_seo.system_prompt)

    def test_proposal_detail_renders_version_switcher_and_seo_checklist(self) -> None:
        """Item 28: /dashboard/proposals/<id>/ deve exibir seletor de versões (2+ propostas) e Checklist SEO."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="seo_reviewer",
            email="seo@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Comparador v1 vs v2",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="334455",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB_COMPARE_28",
            sku_readonly="WD-COMP-28",
            original_title="Mini Processador Eletrico Usb 250ml",
            sold_quantity=0,
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB_COMPARE_28",
                "title": "Mini Processador Eletrico Usb 250ml",
            },
            raw_description_json={
                "plain_text": "Mini processador 250 mL recarregável USB com 3 lâminas em aço inox."
            },
            category_attributes_json=[],
            is_baseline=True,
        )

        p1 = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            extracted_facts_json={"product_type": "Mini Processador", "material": "Aço Inox"},
            proposed_title="Mini Processador Elétrico USB 250ml",
            proposed_description="Cansado de cortar alho? Experimente nosso processador.",
            card_highlights_json=["3 Lâminas Inox"],
            confidence_score=82,
            status=ProposalStatus.PENDING_REVIEW,
        )
        p2 = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            extracted_facts_json={"product_type": "Mini Processador", "material": "Aço Inox"},
            proposed_title="Mini Processador Alimentos Elétrico USB 250mL 3 Lâminas Inox",
            proposed_description=(
                "Mini processador elétrico portátil com copo de 250 mL e 3 lâminas em aço inox "
                "para triturar alho, cebola e temperos com acionamento de 1 toque."
            ),
            proposed_attributes_json=[
                {
                    "id": "MATERIAL",
                    "name": "Material",
                    "value_name": "Aço inox",
                    "source_evidence": "3 lâminas em aço inox",
                }
            ],
            card_highlights_json=[
                "3 Lâminas em Aço Inox",
                "Copo Compacto de 250 mL",
                "Bateria Recarregável via USB",
                "Acionamento Prático em 1 Toque",
            ],
            confidence_score=98,
            status=ProposalStatus.PENDING_REVIEW,
        )

        res = self.client.get(reverse("dashboard:proposal_detail", args=[p2.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Versões desta Proposta:")
        self.assertContains(res, f"#{p1.pk} (v1) — Nota 82")
        self.assertContains(res, f"#{p2.pk} (v2) — Nota 98 [Atual]")
        self.assertContains(res, "Checklist SEO &amp; Qualidade")
        self.assertContains(res, "OK — Copy direta sem clichês")
        self.assertContains(res, "OK — 100% comprovado na fonte")
        self.assertContains(res, "OK — 4/4 curtos")

    def test_tactile_ui_theme_toggle_and_stylesheet_present_on_login_and_dashboard(
        self,
    ) -> None:
        """Item 29: /dashboard/login/ e /dashboard/ devem carregar dashboard.css e o botão data-theme-toggle."""
        login_res = self.client.get(reverse("dashboard:login"))
        self.assertEqual(login_res.status_code, 200)
        self.assertContains(login_res, "dashboard/css/dashboard.css")
        self.assertContains(login_res, "data-theme-toggle")
        self.assertContains(login_res, "otimizador-theme")

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="theme_tester",
            email="theme@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        queue_res = self.client.get(reverse("dashboard:queue"))
        self.assertEqual(queue_res.status_code, 200)
        self.assertContains(queue_res, "dashboard/css/dashboard.css")
        self.assertContains(queue_res, "data-theme-toggle")
        self.assertContains(queue_res, "tabs-pill")

    @patch(
        "apps.governance.views.fetch_ml_autosuggest",
        return_value=["mini processador eletrico usb", "processador alho 250ml"],
    )
    def test_proposal_export_zip_and_ml_keywords_endpoints_and_storefront_simulator_ui(
        self,
        mock_autosuggest: MagicMock,
    ) -> None:
        """Item 30: valida GET export-zip, GET ml-keywords e presença do Simulador de Vitrine em proposal_detail."""
        import zipfile

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="item30_tester",
            email="item30@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        account = MarketplaceAccount.objects.create(
            name="ML Item 30 Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="909090",
        )
        listing = Listing.objects.create(
            account=account,
            external_id="MLB_ITEM30_01",
            sku_readonly="WD-ITEM30-SKU",
            original_title="Mini Processador Eletrico Usb 250ml",
            sold_quantity=1,
            status=ListingStatus.REVIEW,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_ITEM30_01", "title": "Mini Processador"},
            raw_description_json={"plain_text": "Desc original"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            extracted_facts_json={
                "product_type": "Mini Processador",
                "_ml_autosuggest_terms": ["mini processador usb"],
            },
            proposed_title="Mini Processador Alimentos Elétrico USB 250mL 3 Lâminas Inox",
            proposed_description="Descrição completa pronta para vitrine.",
            proposed_attributes_json=[
                {
                    "id": "MATERIAL",
                    "name": "Material",
                    "value_name": "Aço inox",
                    "source_evidence": "Fonte",
                },
                {
                    "id": "SELLER_SKU",
                    "name": "SKU",
                    "value_name": "WD-ITEM30-SKU",
                    "source_evidence": "Bloqueado",
                },
            ],
            card_highlights_json=["3 Lâminas em Aço Inox", "Copo Compacto 250 mL"],
            confidence_score=95,
            status=ProposalStatus.PENDING_REVIEW,
        )

        # 1. Página proposal_detail exibe botão export-zip, Autosuggest e Simulador de Vitrine
        detail_res = self.client.get(
            reverse("dashboard:proposal_detail", args=[proposal.pk])
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Baixar Kit Completo (.ZIP)")
        self.assertContains(detail_res, "Termos Reais do ML (Autosuggest)")
        self.assertContains(detail_res, "Simulador de Vitrine Comprador")
        self.assertContains(detail_res, "Mobile (390px)")

        # 2. Endpoint GET /dashboard/proposals/<id>/ml-keywords/?q=processador
        kw_res = self.client.get(
            f"{reverse('dashboard:proposal_ml_keywords', args=[proposal.pk])}?q=processador"
        )
        self.assertEqual(kw_res.status_code, 200)
        kw_json = kw_res.json()
        self.assertEqual(kw_json["query"], "processador")
        self.assertEqual(
            kw_json["suggestions"],
            ["mini processador eletrico usb", "processador alho 250ml"],
        )
        mock_autosuggest.assert_called_once_with("processador", limit=8)

        # 3. Endpoint GET /dashboard/proposals/<id>/export-zip/
        zip_res = self.client.get(
            reverse("dashboard:proposal_export_zip", args=[proposal.pk])
        )
        self.assertEqual(zip_res.status_code, 200)
        self.assertEqual(zip_res["Content-Type"], "application/zip")
        self.assertIn(
            f"kit_MLB_ITEM30_01_proposta_{proposal.pk}.zip",
            zip_res["Content-Disposition"],
        )
        with zipfile.ZipFile(BytesIO(zip_res.content), mode="r") as zf:
            copy_content = zf.read("00_copy_e_ficha.txt").decode("utf-8")
            self.assertIn("Mini Processador Alimentos Elétrico USB", copy_content)
            self.assertIn("AVISO PRE-FLIGHT MERCADO LIVRE", copy_content)
            self.assertNotIn("WD-ITEM30-SKU", copy_content)
            self.assertNotIn("SELLER_SKU", copy_content)

    def test_proposals_bulk_action_approve_safe_90_and_reject_selected(self) -> None:
        """Item 31: POST /dashboard/proposals/bulk-action/ aprova apenas propostas >= 90 sem alertas em approve_safe_90."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="bulk_reviewer",
            email="bulk@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Bulk Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="707070",
        )
        listing = Listing.objects.create(
            account=acc,
            external_id="MLB_BULK_01",
            original_title="Produto Bulk",
            status=ListingStatus.REVIEW,
        )
        snap = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_BULK_01"},
            raw_description_json={},
            category_attributes_json=[],
            is_baseline=True,
        )

        p_safe = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Título Seguro Nota 96",
            proposed_description="Descrição segura",
            confidence_score=96,
            auditor_warnings=[],
            status=ProposalStatus.PENDING_REVIEW,
        )
        p_low_score = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Título Nota 75",
            proposed_description="Descrição com nota baixa",
            confidence_score=75,
            auditor_warnings=[],
            status=ProposalStatus.PENDING_REVIEW,
        )
        p_with_warn = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Título Nota 92 Com Alerta",
            proposed_description="Descrição com alerta",
            confidence_score=92,
            auditor_warnings=["Alerta de clichê"],
            status=ProposalStatus.PENDING_REVIEW,
        )

        # 1. approve_safe_90: deve aprovar apenas p_safe e pular p_low_score e p_with_warn
        res_safe = self.client.post(
            reverse("dashboard:proposals_bulk_action"),
            {
                "bulk_action": "approve_safe_90",
                "proposal_ids": [str(p_safe.pk), str(p_low_score.pk), str(p_with_warn.pk)],
            },
            follow=True,
        )
        self.assertEqual(res_safe.status_code, 200)
        self.assertContains(res_safe, "1 aprovada(s), 2 pulada(s)")

        p_safe.refresh_from_db()
        p_low_score.refresh_from_db()
        p_with_warn.refresh_from_db()
        self.assertEqual(p_safe.status, ProposalStatus.APPROVED)
        self.assertEqual(p_low_score.status, ProposalStatus.PENDING_REVIEW)
        self.assertEqual(p_with_warn.status, ProposalStatus.PENDING_REVIEW)

        # 2. reject_selected: deve rejeitar p_low_score e p_with_warn
        res_rej = self.client.post(
            reverse("dashboard:proposals_bulk_action"),
            {
                "bulk_action": "reject_selected",
                "proposal_ids": [str(p_low_score.pk), str(p_with_warn.pk)],
            },
            follow=True,
        )
        self.assertEqual(res_rej.status_code, 200)
        p_low_score.refresh_from_db()
        p_with_warn.refresh_from_db()
        self.assertEqual(p_low_score.status, ProposalStatus.REJECTED)
        self.assertEqual(p_with_warn.status, ProposalStatus.REJECTED)

    @patch("apps.governance.views.OptimizationPipelineService.run_for_listing")
    def test_catalog_bulk_action_optimize_selected_and_import_endpoints(
        self,
        mock_run_pipeline: MagicMock,
    ) -> None:
        """Item 31: valida POST /dashboard/catalog/bulk-action/, GET sample-csv e POST /dashboard/catalog/import/."""
        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="catalog_bulk_op",
            email="cbulk@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Import Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="808080",
        )

        # 1. GET sample-csv
        sample_res = self.client.get(reverse("dashboard:catalog_import_sample_csv"))
        self.assertEqual(sample_res.status_code, 200)
        self.assertIn("modelo_importacao_produtos.csv", sample_res["Content-Disposition"])

        # 2. POST import CSV com foto vinculada
        csv_content = (
            "external_id,sku_readonly,title,description,sold_quantity,image_filename\n"
            "MLB_CSV_IMP_01,WD-IMP-01,Suporte Notebook Alumínio Dobrável,Suporte articulado,0,suporte_alum.jpg\n"
        ).encode("utf-8")
        csv_upload = SimpleUploadedFile(
            name="planilha_lote.csv",
            content=csv_content,
            content_type="text/csv",
        )
        photo_upload = _build_in_memory_jpeg("suporte_alum.jpg")

        imp_res = self.client.post(
            reverse("dashboard:catalog_import"),
            {
                "import_mode": "csv",
                "account_id": str(acc.pk),
                "csv_file": csv_upload,
                "images": [photo_upload],
            },
            follow=True,
        )
        self.assertEqual(imp_res.status_code, 200)
        self.assertContains(imp_res, "1 produto(s) importado(s)")
        imported_listing = Listing.objects.get(external_id="MLB_CSV_IMP_01")

        # 3. POST import em modo photos
        photo_batch_file = _build_in_memory_jpeg("Luminaria_Mesa_Led_Usb.jpg")
        imp_photo_res = self.client.post(
            reverse("dashboard:catalog_import"),
            {
                "import_mode": "photos",
                "account_id": str(acc.pk),
                "photo_batch": [photo_batch_file],
            },
            follow=True,
        )
        self.assertEqual(imp_photo_res.status_code, 200)
        photo_listing = Listing.objects.filter(
            original_title="Luminaria Mesa Led Usb"
        ).first()
        self.assertIsNotNone(photo_listing)

        # 4. POST catalog_bulk_action (optimize_selected)
        bulk_opt_res = self.client.post(
            reverse("dashboard:catalog_bulk_action"),
            {
                "bulk_action": "optimize_selected",
                "listing_ids": [str(imported_listing.pk), str(photo_listing.pk)],
            },
            follow=True,
        )
        self.assertEqual(bulk_opt_res.status_code, 200)
        self.assertContains(bulk_opt_res, "2 anúncio(s) otimizado(s)")
        self.assertEqual(mock_run_pipeline.call_count, 2)

    def test_build_word_diff_segments_and_proposal_detail_diff_and_shortcuts_ui(
        self,
    ) -> None:
        """Item 31: valida build_word_diff (equal, add, del) e renderização do Diff + Atalhos em proposal_detail."""
        diff_res = build_word_diff(
            "Mini Processador Eletrico 250ml",
            "Mini Processador Alimentos Elétrico USB 250mL",
        )
        kinds = {seg["kind"] for seg in diff_res}
        self.assertIn("equal", kinds)
        self.assertIn("add", kinds)
        self.assertIn("del", kinds)
        self.assertGreater(diff_res.added_words, 0)
        self.assertGreater(diff_res.removed_words, 0)
        self.assertGreater(diff_res.unchanged_words, 0)

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="diff_shortcut_op",
            email="diff@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Diff Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="606060",
        )
        listing = Listing.objects.create(
            account=acc,
            external_id="MLB_DIFF_31",
            original_title="Mini Processador Eletrico 250ml",
            status=ListingStatus.REVIEW,
        )
        snap = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB_DIFF_31",
                "title": "Mini Processador Eletrico 250ml",
            },
            raw_description_json={"plain_text": "Descrição curta original."},
            category_attributes_json=[],
            is_baseline=True,
        )
        p1 = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Mini Processador Alimentos Elétrico USB 250mL",
            proposed_description="Descrição expandida com especificações reais.",
            status=ProposalStatus.PENDING_REVIEW,
        )
        p2 = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Mini Processador Triturador Elétrico USB 250mL Inox",
            proposed_description="Descrição v2 calibrada sem clichês.",
            status=ProposalStatus.PENDING_REVIEW,
        )

        detail_res = self.client.get(
            f"{reverse('dashboard:proposal_detail', args=[p1.pk])}?compare_with={p2.pk}"
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Diff Visual Palavra por Palavra")
        self.assertContains(detail_res, "diff__seg--add")
        self.assertContains(detail_res, "diff__seg--del")
        self.assertContains(detail_res, "id-next-proposal-link")
        self.assertContains(detail_res, "id-shortcuts-modal")
        self.assertContains(detail_res, "Atalhos de Teclado — Modo Revisão Rápida")

    @patch("apps.governance.views.generate_videos_for_proposal")
    def test_item32_source_photos_studio_presets_audio_track_and_store_branding(
        self,
        mock_gen_videos: MagicMock,
    ) -> None:
        """Item 32: valida ListingSourceImage upload/delete, StudioPreset save/delete, AudioTrack BGM e branding da loja."""
        from apps.media_studio.models import AudioTrack, ListingSourceImage, StudioPreset

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="studio_v2_op",
            email="v2studio@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Studio v2 Store",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="515151",
        )
        listing = Listing.objects.create(
            account=acc,
            external_id="MLB_STUDIO_V2",
            original_title="Produto Estúdio v2",
            status=ListingStatus.REVIEW,
        )
        snap = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_STUDIO_V2"},
            raw_description_json={},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Produto Estúdio v2 Otimizado",
            proposed_description="Descrição v2",
            status=ProposalStatus.PENDING_REVIEW,
        )

        # 1. Upload múltiplo de ListingSourceImage
        p_front = _build_in_memory_jpeg("frente_v2.jpg")
        p_detail = _build_in_memory_jpeg("detalhe_v2.jpg")
        up_res = self.client.post(
            reverse("dashboard:proposal_source_photos_upload", args=[proposal.pk]),
            {
                "label": "Frente & Detalhe",
                "source_photos": [p_front, p_detail],
            },
        )
        self.assertEqual(up_res.status_code, 302)
        self.assertEqual(
            ListingSourceImage.objects.filter(listing=listing).count(),
            2,
        )
        first_photo = ListingSourceImage.objects.filter(listing=listing).first()
        self.assertIsNotNone(first_photo)

        # 2. Excluir uma ListingSourceImage
        del_photo_res = self.client.post(
            reverse(
                "dashboard:proposal_source_photo_delete",
                args=[proposal.pk, first_photo.pk],
            )
        )
        self.assertEqual(del_photo_res.status_code, 302)
        self.assertEqual(
            ListingSourceImage.objects.filter(listing=listing).count(),
            1,
        )

        # 3. Upload de BGM na geração de vídeo cria AudioTrack reutilizável
        mock_gen_videos.return_value = [MagicMock(), MagicMock()]
        bgm_upload = SimpleUploadedFile(
            name="batida_comercial_loja.mp3",
            content=b"ID3fakemp3track",
            content_type="audio/mpeg",
        )
        vid_res = self.client.post(
            reverse("dashboard:proposal_generate_videos", args=[proposal.pk]),
            {
                "voice": "pt-BR-FranciscaNeural",
                "rate": "+8%",
                "motion_style": "ken_burns",
                "bgm_volume": "0.12",
                "bgm_file": bgm_upload,
            },
        )
        self.assertEqual(vid_res.status_code, 302)
        track = AudioTrack.objects.filter(name="batida_comercial_loja").first()
        self.assertIsNotNone(track)

        # 4. Criar e excluir StudioPreset vinculado à AudioTrack
        save_preset_res = self.client.post(
            reverse("dashboard:studio_preset_save"),
            {
                "proposal_id": str(proposal.pk),
                "name": "Preset Oficial MP072 Escuro",
                "card_theme": "mp072_dark",
                "rembg_model": "silueta",
                "add_contact_shadow": "1",
                "voice": "pt-BR-AntonioNeural",
                "rate": "+15%",
                "motion_style": "ken_burns",
                "bgm_track_id": str(track.pk),
                "bgm_volume": "0.18",
            },
        )
        self.assertEqual(save_preset_res.status_code, 302)
        preset = StudioPreset.objects.get(name="Preset Oficial MP072 Escuro")
        self.assertEqual(preset.card_theme, "mp072_dark")
        self.assertEqual(preset.bgm_track, track)

        del_preset_res = self.client.post(
            reverse("dashboard:studio_preset_delete", args=[preset.pk]),
            {"proposal_id": str(proposal.pk)},
        )
        self.assertEqual(del_preset_res.status_code, 302)
        self.assertFalse(
            StudioPreset.objects.filter(pk=preset.pk).exists()
        )

        # 5. Atualizar identidade visual da loja (card_palette e brand_tagline) em /dashboard/accounts/<id>/update/
        upd_acc_res = self.client.post(
            reverse("dashboard:account_update", args=[acc.pk]),
            {
                "name": "ML Studio v2 Store",
                "max_daily_patches": "60",
                "card_palette": "mp072_dark",
                "brand_tagline": "Loja Oficial • Nota Fiscal",
                "is_active": "1",
            },
        )
        self.assertEqual(upd_acc_res.status_code, 302)
        acc.refresh_from_db()
        self.assertEqual(acc.card_palette, "mp072_dark")
        self.assertEqual(acc.brand_tagline, "Loja Oficial • Nota Fiscal")

    def test_item33_audit_event_timeline_wedrop_check_endpoint_and_publish_window_account_update(
        self,
    ) -> None:
        """Item 33: valida Timeline AuditEvent na revisão, POST wedrop-check, painel WeDrop em quotas e janela segura na conta."""
        from apps.catalog.models import WeDropCheckStatusChoices, WeDropIntegrityCheck
        from apps.governance.models import AuditEvent, AuditEventTypeChoices

        User = get_user_model()
        staff_user = User.objects.create_superuser(
            username="item33_gov_op",
            email="gov33@example.com",
            password="password123",
        )
        self.client.force_login(staff_user)

        acc = MarketplaceAccount.objects.create(
            name="ML Governança 33",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="LOCAL_SANDBOX_SELLER",
        )
        listing = Listing.objects.create(
            account=acc,
            external_id="MLB_GOV_33",
            sku_readonly="WD-GOV-33",
            original_title="Fone Bluetooth Sem Fio",
            status=ListingStatus.REVIEW,
        )
        snap = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB_GOV_33",
                "title": "Fone Bluetooth Sem Fio",
                "price": 149.90,
                "available_quantity": 8,
                "seller_custom_field": "WD-GOV-33",
                "attributes": [{"id": "SELLER_SKU", "value_name": "WD-GOV-33"}],
            },
            raw_description_json={"plain_text": "Fone Bluetooth 5.3"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Fone de Ouvido Bluetooth 5.3 Sem Fio Com Microfone",
            proposed_description="Fone Bluetooth 5.3 com estojo de recarga.",
            status=ProposalStatus.PENDING_REVIEW,
        )

        # 1. Salvar rascunho grava AuditEvent(EDITED) e aprovar grava AuditEvent(APPROVED)
        draft_res = self.client.post(
            reverse("dashboard:proposal_detail", args=[proposal.pk]),
            {
                "action": "save_draft",
                "proposed_title": "Fone de Ouvido Bluetooth 5.3 Sem Fio Intra-Auricular",
                "proposed_description": "Fone Bluetooth 5.3 com estojo de recarga.",
            },
        )
        self.assertEqual(draft_res.status_code, 302)
        self.assertTrue(
            AuditEvent.objects.filter(
                listing=listing,
                proposal=proposal,
                event_type=AuditEventTypeChoices.EDITED,
            ).exists()
        )

        approve_res = self.client.post(
            reverse("dashboard:proposal_detail", args=[proposal.pk]),
            {
                "action": "save_approve",
                "proposed_title": "Fone de Ouvido Bluetooth 5.3 Sem Fio Intra-Auricular",
                "proposed_description": "Fone Bluetooth 5.3 com estojo de recarga.",
            },
        )
        self.assertEqual(approve_res.status_code, 302)
        self.assertTrue(
            AuditEvent.objects.filter(
                listing=listing,
                proposal=proposal,
                event_type=AuditEventTypeChoices.APPROVED,
            ).exists()
        )

        # 2. Disparo manual do Guardião WeDrop via POST /dashboard/proposals/<id>/wedrop-check/
        wedrop_res = self.client.post(
            reverse("dashboard:proposal_wedrop_check", args=[proposal.pk]),
            follow=True,
        )
        self.assertEqual(wedrop_res.status_code, 200)
        check = WeDropIntegrityCheck.objects.filter(
            listing=listing,
            proposal=proposal,
        ).first()
        self.assertIsNotNone(check)
        self.assertEqual(check.status, WeDropCheckStatusChoices.OK)
        self.assertContains(wedrop_res, "Timeline &amp; Guardião")
        self.assertContains(wedrop_res, "sec-audit-timeline")
        self.assertContains(wedrop_res, "Guardião WeDrop Pós-Patch")

        # 3. Painel global do Guardião WeDrop em /dashboard/quotas/
        quotas_res = self.client.get(reverse("dashboard:quotas_dashboard"))
        self.assertEqual(quotas_res.status_code, 200)
        self.assertContains(
            quotas_res,
            "Guardião WeDrop — Últimas Verificações",
        )
        self.assertContains(quotas_res, "MLB_GOV_33")

        # 4. Configuração da Janela Segura de Publicação em /dashboard/accounts/<id>/update/
        win_res = self.client.post(
            reverse("dashboard:account_update", args=[acc.pk]),
            {
                "name": "ML Governança 33",
                "max_daily_patches": "45",
                "publish_window_form_present": "1",
                "publish_window_enabled": "1",
                "publish_window_start_hour": "9",
                "publish_window_end_hour": "20",
                "is_active": "1",
            },
        )
        self.assertEqual(win_res.status_code, 302)
        acc.refresh_from_db()
        self.assertTrue(acc.publish_window_enabled)
        self.assertEqual(acc.publish_window_start_hour, 9)
        self.assertEqual(acc.publish_window_end_hour, 20)
