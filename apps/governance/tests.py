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
                "source_image": photo,
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Capa Fundo Branco 1200x1200 e Cards Informativos")
        mock_gen_images.assert_called_once()
        called_kwargs = mock_gen_images.call_args.kwargs
        self.assertIsNotNone(called_kwargs["source_image_path"])
