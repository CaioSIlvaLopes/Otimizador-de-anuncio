"""Testes unitários do app catalog (WatcherService, Pre-Flight Check, Publicação, Cota Diária e Rollback)."""
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts_vault.models import ChannelChoices, MarketplaceAccount
from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
)
from apps.catalog.services.importer import (
    build_sample_import_csv,
    import_listings_from_csv,
    import_listings_from_photos,
)
from apps.catalog.services.publisher import (
    build_safe_patch_payload,
    publish_proposal,
    simulate_proposal_patch,
)
from apps.catalog.services.rollback import rollback_listing_to_baseline
from apps.catalog.services.watcher import sync_account_listings
from apps.governance.models import DailyQuotaLog
from apps.marketplaces.exceptions import DailyPatchQuotaExceededError


class CatalogWatcherAndSnapshotTests(TestCase):
    """Suíte de testes para Listing, ListingSnapshot, Watcher, Pre-Flight, Publisher e Rollback."""

    def setUp(self) -> None:
        self.account = MarketplaceAccount.objects.create(
            name="ML Principal WeDrop",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="99887766",
            max_daily_patches=2,
            is_active=True,
        )

    def _build_mock_adapter(
        self,
        recent_ids: list[str],
        details_by_id: dict[str, dict],
        descriptions_by_id: dict[str, dict] | None = None,
        category_attrs: list[dict] | None = None,
    ) -> MagicMock:
        adapter = MagicMock()
        adapter.fetch_recent_listings.return_value = recent_ids
        adapter.get_listing_details.side_effect = lambda ext_id: details_by_id[ext_id]
        if descriptions_by_id is not None:
            adapter.get_listing_description.side_effect = (
                lambda ext_id: descriptions_by_id.get(ext_id, {"plain_text": ""})
            )
        else:
            adapter.get_listing_description.return_value = {
                "plain_text": "Descrição original da WeDrop"
            }
        adapter.get_category_attributes.return_value = category_attrs or [
            {"id": "BRAND", "name": "Marca"},
        ]
        return adapter

    @patch("apps.catalog.services.watcher.get_adapter_for_account")
    def test_atomic_creation_of_listing_and_baseline_snapshot(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Deve criar Listing + ListingSnapshot(is_baseline=True) para um anúncio novo."""
        item_payload = {
            "id": "MLB1001",
            "title": "Cafeteira Expresso Portátil",
            "category_id": "MLB1234",
            "seller_custom_field": "WD-CAFE-01",
            "sold_quantity": 0,
            "status": "active",
        }
        mock_adapter = self._build_mock_adapter(
            recent_ids=["MLB1001"],
            details_by_id={"MLB1001": item_payload},
        )
        mock_get_adapter.return_value = mock_adapter

        summary = sync_account_listings(self.account, limit=5)

        self.assertEqual(summary["detected"], 1)
        self.assertEqual(summary["updated_existing"], 0)
        self.assertEqual(summary["errors"], [])

        listing = Listing.objects.get(account=self.account, external_id="MLB1001")
        self.assertEqual(listing.sku_readonly, "WD-CAFE-01")
        self.assertEqual(listing.original_title, "Cafeteira Expresso Portátil")
        self.assertEqual(listing.category_id, "MLB1234")
        self.assertEqual(listing.sold_quantity, 0)
        self.assertEqual(listing.status, ListingStatus.DETECTED)

        snapshots = list(listing.snapshots.all())
        self.assertEqual(len(snapshots), 1)
        snapshot = snapshots[0]
        self.assertTrue(snapshot.is_baseline)
        self.assertEqual(snapshot.raw_item_json["id"], "MLB1001")
        self.assertEqual(
            snapshot.raw_description_json["plain_text"],
            "Descrição original da WeDrop",
        )
        self.assertEqual(snapshot.category_attributes_json[0]["id"], "BRAND")

    @patch("apps.catalog.services.watcher.get_adapter_for_account")
    def test_sku_extraction_from_seller_custom_field_and_seller_sku_attribute(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Deve extrair sku_readonly tanto de seller_custom_field quanto do atributo SELLER_SKU."""
        details_by_id = {
            "MLB2001": {
                "id": "MLB2001",
                "title": "Produto com seller_custom_field",
                "category_id": "MLB555",
                "seller_custom_field": "SKU-DIRECT-10",
                "sold_quantity": 1,
                "status": "active",
            },
            "MLB2002": {
                "id": "MLB2002",
                "title": "Produto com atributo SELLER_SKU",
                "category_id": "MLB555",
                "seller_custom_field": None,
                "attributes": [
                    {"id": "BRAND", "value_name": "Genérica"},
                    {"id": "SELLER_SKU", "value_name": "SKU-ATTR-20"},
                ],
                "sold_quantity": 0,
                "status": "active",
            },
        }
        mock_adapter = self._build_mock_adapter(
            recent_ids=["MLB2001", "MLB2002"],
            details_by_id=details_by_id,
        )
        mock_get_adapter.return_value = mock_adapter

        summary = sync_account_listings(self.account, limit=5)
        self.assertEqual(summary["detected"], 2)

        l1 = Listing.objects.get(external_id="MLB2001")
        l2 = Listing.objects.get(external_id="MLB2002")
        self.assertEqual(l1.sku_readonly, "SKU-DIRECT-10")
        self.assertEqual(l2.sku_readonly, "SKU-ATTR-20")
        mock_adapter.get_category_attributes.assert_called_once_with("MLB555")

    @patch("apps.catalog.services.watcher.get_adapter_for_account")
    def test_watcher_idempotency_updates_sold_quantity_without_duplicating_snapshot(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Rodar o Watcher 2 vezes não duplica Listing nem Snapshot, mas atualiza sold_quantity."""
        first_payload = {
            "id": "MLB3001",
            "title": "Fone Sem Fio",
            "category_id": "MLB1055",
            "seller_custom_field": "WD-FONE-3",
            "sold_quantity": 0,
            "status": "active",
        }
        second_payload = {
            **first_payload,
            "sold_quantity": 5,
            "status": "paused",
        }

        mock_adapter = self._build_mock_adapter(
            recent_ids=["MLB3001"],
            details_by_id={"MLB3001": first_payload},
        )
        mock_get_adapter.return_value = mock_adapter

        first_run = sync_account_listings(self.account, limit=5)
        self.assertEqual(first_run["detected"], 1)
        self.assertEqual(first_run["updated_existing"], 0)

        mock_adapter.get_listing_details.side_effect = lambda _: second_payload
        second_run = sync_account_listings(self.account, limit=5)
        self.assertEqual(second_run["detected"], 0)
        self.assertEqual(second_run["updated_existing"], 1)

        self.assertEqual(Listing.objects.count(), 1)
        self.assertEqual(ListingSnapshot.objects.count(), 1)

        listing = Listing.objects.get(external_id="MLB3001")
        self.assertEqual(listing.sold_quantity, 5)
        self.assertEqual(listing.marketplace_status, "paused")

    def test_listing_snapshot_is_strictly_immutable(self) -> None:
        """Tentar alterar e salvar ou excluir um ListingSnapshot existente deve lançar ValueError."""
        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB4001",
            original_title="Item Teste Imutável",
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB4001", "title": "Original"},
            raw_description_json={"plain_text": "Texto original"},
            category_attributes_json=[],
            is_baseline=True,
        )

        snapshot.raw_item_json = {"id": "MLB4001", "title": "Adulterado"}
        with self.assertRaises(ValueError):
            snapshot.save()

        with self.assertRaises(ValueError):
            snapshot.delete()

    @patch("apps.catalog.services.watcher.get_adapter_for_account")
    def test_watcher_skips_account_when_circuit_breaker_is_open(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Contas com is_paused_by_circuit_breaker=True devem ser puladas sem chamar o adapter."""
        self.account.is_paused_by_circuit_breaker = True
        self.account.save()

        summary = sync_account_listings(self.account, limit=5)
        self.assertEqual(summary["detected"], 0)
        self.assertEqual(summary["skipped"], 1)
        mock_get_adapter.assert_not_called()

    @patch("apps.catalog.services.watcher.get_adapter_for_account")
    def test_run_watcher_management_command(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Valida execução do comando CLI python manage.py run_watcher."""
        mock_adapter = self._build_mock_adapter(
            recent_ids=["MLB5001"],
            details_by_id={
                "MLB5001": {
                    "id": "MLB5001",
                    "title": "Mouse Gamer RGB",
                    "category_id": "MLB1714",
                    "seller_custom_field": "WD-MOUSE-9",
                    "sold_quantity": 2,
                    "status": "active",
                }
            },
        )
        mock_get_adapter.return_value = mock_adapter

        out = StringIO()
        call_command(
            "run_watcher",
            f"--account-id={self.account.pk}",
            "--limit=5",
            stdout=out,
        )
        output = out.getvalue()
        self.assertIn("Novos detectados: 1", output)
        self.assertIn("MLB5001", output)
        self.assertIn("WD-MOUSE-9", output)

    def test_preflight_check_omits_title_when_sold_quantity_greater_than_zero(
        self,
    ) -> None:
        """Pre-Flight Check deve remover automaticamente title quando sold_quantity > 0."""
        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB6001",
            original_title="Fone Original",
            sold_quantity=3,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB6001", "title": "Fone Original"},
            raw_description_json={"plain_text": "Desc original"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Fone Bluetooth 5.3 TWS Esportivo",
            proposed_description="Nova descrição otimizada.",
            proposed_attributes_json=[
                {"id": "BRAND", "name": "Marca", "value_name": "Genérica"}
            ],
        )

        payload, warnings = build_safe_patch_payload(proposal)
        self.assertNotIn("title", payload)
        self.assertEqual(payload["description"], "Nova descrição otimizada.")
        self.assertEqual(
            payload["attributes"],
            [{"id": "BRAND", "value_name": "Genérica"}],
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn("Título omitido automaticamente no Pre-Flight", warnings[0])

        sim = simulate_proposal_patch(proposal)
        self.assertTrue(sim["dry_run"])
        self.assertNotIn("title", sim["payload"])

    def test_simulate_proposal_patch_returns_media_plan_with_white_bg_cover_first(
        self,
    ) -> None:
        """simulate_proposal_patch deve retornar media_plan com WHITE_BG_COVER em 1º lugar."""
        from django.core.files.base import ContentFile
        from apps.media_studio.models import MediaAsset, MediaAssetStatus, MediaAssetType

        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB6500",
            original_title="Produto Media Plan",
            sold_quantity=0,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB6500", "title": "Produto Media Plan"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Produto Media Plan Otimizado",
            proposed_description="Descrição nova.",
        )

        # Cria Card Specs antes da Capa para garantir que a ordenação coloca WHITE_BG_COVER em 1º
        card_specs = MediaAsset.objects.create(
            proposal=proposal,
            asset_type=MediaAssetType.INFO_CARD_SPECS,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
        )
        card_specs.file.save("specs.png", ContentFile(b"fakepng"), save=True)

        cover = MediaAsset.objects.create(
            proposal=proposal,
            asset_type=MediaAssetType.WHITE_BG_COVER,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
        )
        cover.file.save("cover.jpg", ContentFile(b"fakejpg"), save=True)

        card_benefits = MediaAsset.objects.create(
            proposal=proposal,
            asset_type=MediaAssetType.INFO_CARD_BENEFITS,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
        )
        card_benefits.file.save("benefits.png", ContentFile(b"fakepng"), save=True)

        card_package = MediaAsset.objects.create(
            proposal=proposal,
            asset_type=MediaAssetType.INFO_CARD_PACKAGE,
            status=MediaAssetStatus.READY,
            width=1200,
            height=1200,
        )
        card_package.file.save("package.png", ContentFile(b"fakepng"), save=True)

        sim = simulate_proposal_patch(proposal, include_media=True)
        ordered_pics = sim["media_plan"]["ordered_pictures"]
        self.assertEqual(len(ordered_pics), 4)
        self.assertEqual(ordered_pics[0]["asset_type"], MediaAssetType.WHITE_BG_COVER)
        self.assertEqual(ordered_pics[0]["position"], 1)
        self.assertEqual(ordered_pics[1]["asset_type"], MediaAssetType.INFO_CARD_BENEFITS)
        self.assertEqual(ordered_pics[2]["asset_type"], MediaAssetType.INFO_CARD_SPECS)
        self.assertEqual(ordered_pics[3]["asset_type"], MediaAssetType.INFO_CARD_PACKAGE)
        self.assertIn("pictures", sim["payload"])
        self.assertNotIn("price", sim["payload"])
        self.assertNotIn("seller_custom_field", sim["payload"])

    @override_settings(MARKETPLACE_WRITE_ENABLED=True)
    @patch("apps.catalog.services.publisher.get_adapter_for_account")
    def test_publish_proposal_enforces_max_daily_patches_quota(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Deve bloquear envio quando a loja atingir max_daily_patches no DailyQuotaLog."""
        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB7001",
            original_title="Produto Cota",
            sold_quantity=0,
        )
        snapshot = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB7001", "title": "Produto Cota"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snapshot,
            proposed_title="Produto Cota Otimizado",
            proposed_description="Descrição nova",
        )

        mock_adapter = MagicMock()
        mock_adapter.get_listing_details.return_value = {
            "id": "MLB7001",
            "sold_quantity": 0,
            "status": "active",
        }
        mock_adapter.patch_content.return_value = {"item_updated": True}
        mock_get_adapter.return_value = mock_adapter

        # max_daily_patches=2 na conta criada no setUp
        publish_proposal(proposal)
        publish_proposal(proposal)

        quota = DailyQuotaLog.get_today()
        self.assertEqual(quota.get_account_patches_count(self.account), 2)
        self.assertFalse(quota.can_send_patch(self.account))

        # 3ª tentativa no mesmo dia deve lançar DailyPatchQuotaExceededError
        with self.assertRaises(DailyPatchQuotaExceededError):
            publish_proposal(proposal)

    @override_settings(MARKETPLACE_WRITE_ENABLED=True)
    @patch("apps.catalog.services.rollback.get_adapter_for_account")
    def test_rollback_listing_to_baseline_strips_forbidden_fields_and_respects_sold_quantity(
        self,
        mock_get_adapter: MagicMock,
    ) -> None:
        """Rollback deve restaurar snapshot baseline sem campos proibidos e respeitar sold_quantity > 0."""
        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB8001",
            original_title="Título Original Baseline",
            sold_quantity=4,
            status=ListingStatus.PUBLISHED,
        )
        ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB8001",
                "title": "Título Original Baseline",
                "price": 99.90,
                "available_quantity": 10,
                "seller_custom_field": "WD-RB-01",
                "attributes": [
                    {"id": "BRAND", "value_name": "Marca Original"},
                    {"id": "SELLER_SKU", "value_name": "WD-RB-01"},
                    {"id": "RO_ATTR", "value_name": "Valor Read Only"},
                ],
            },
            raw_description_json={"plain_text": "Descrição original baseline."},
            category_attributes_json=[
                {"id": "BRAND", "name": "Marca", "tags": {}},
                {"id": "SELLER_SKU", "name": "SKU", "tags": {"hidden": True}},
                {"id": "RO_ATTR", "name": "RO", "tags": {"read_only": True}},
            ],
            is_baseline=True,
        )

        # 1. Dry-run
        dry = rollback_listing_to_baseline(listing, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertNotIn("title", dry["payload"])
        self.assertNotIn("price", dry["payload"])
        self.assertNotIn("seller_custom_field", dry["payload"])
        self.assertEqual(
            dry["payload"]["description"],
            "Descrição original baseline.",
        )
        self.assertEqual(
            dry["payload"]["attributes"],
            [{"id": "BRAND", "value_name": "Marca Original"}],
        )

        # 2. Execução real com mock adapter
        mock_adapter = MagicMock()
        mock_adapter.get_listing_details.return_value = {
            "id": "MLB8001",
            "sold_quantity": 4,
            "status": "active",
        }
        mock_adapter.patch_content.return_value = {"description_updated": True}
        mock_get_adapter.return_value = mock_adapter

        live_rb = rollback_listing_to_baseline(listing, dry_run=False)
        self.assertFalse(live_rb["dry_run"])
        listing.refresh_from_db()
        self.assertEqual(listing.status, ListingStatus.DETECTED)
        mock_adapter.patch_content.assert_called_once()

    def test_import_listings_from_csv_comma_and_semicolon_with_photo_matching_and_no_duplicates(
        self,
    ) -> None:
        """Item 31: import_listings_from_csv deve aceitar ',' e ';', vincular fotos e ignorar external_id duplicado."""
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        sample_bytes = build_sample_import_csv()
        self.assertTrue(sample_bytes.startswith(b"\xef\xbb\xbf"))

        img = Image.new("RGB", (300, 300), (27, 38, 50))
        img_buf = BytesIO()
        img.save(img_buf, format="JPEG")
        uploaded_photo = SimpleUploadedFile(
            name="garrafa_inox_500ml.jpg",
            content=img_buf.getvalue(),
            content_type="image/jpeg",
        )

        # 1. Importa o CSV modelo (delimitador ',') vinculando garrafa_inox_500ml.jpg
        res_1 = import_listings_from_csv(
            account=self.account,
            csv_file=BytesIO(sample_bytes),
            uploaded_images=[uploaded_photo],
        )
        self.assertEqual(res_1["imported"], 2)
        self.assertEqual(res_1["skipped_existing"], 0)
        self.assertEqual(res_1["invalid_rows"], 0)

        l_garrafa = Listing.objects.get(
            account=self.account,
            external_id="MLB9000001001",
        )
        self.assertEqual(l_garrafa.sku_readonly, "WD-GARRAFA-500")
        snap_garrafa = l_garrafa.snapshots.filter(is_baseline=True).first()
        self.assertIsNotNone(snap_garrafa)
        self.assertIn("local_source_image_path", snap_garrafa.raw_item_json)

        # 2. Importa CSV com delimitador ';' contendo 1 external_id já existente + 1 novo + 1 linha sem título
        semicolon_csv = (
            "external_id;sku_readonly;title;description;sold_quantity;image_filename\n"
            "MLB9000001001;WD-GARRAFA-500;Garrafa Duplicada;Desc;0;\n"
            "MLB9000001003;WD-FACA-INOX;Faca Chef Inox 8 Polegadas;Faca profissional;3;\n"
            "MLB9000001004;WD-SEM-TITULO;; Linha inválida sem título;0;\n"
        ).encode("utf-8")
        res_2 = import_listings_from_csv(
            account=self.account,
            csv_file=BytesIO(semicolon_csv),
        )
        self.assertEqual(res_2["imported"], 1)
        self.assertEqual(res_2["skipped_existing"], 1)
        self.assertEqual(res_2["invalid_rows"], 1)

        l_faca = Listing.objects.get(
            account=self.account,
            external_id="MLB9000001003",
        )
        self.assertEqual(l_faca.sold_quantity, 3)

    def test_import_listings_from_photos_batch_creates_listings_and_immutable_baselines(
        self,
    ) -> None:
        """Item 31: import_listings_from_photos deve criar 1 Listing + Snapshot Baseline por imagem válida."""
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        img = Image.new("RGB", (250, 250), (44, 59, 77))
        buf = BytesIO()
        img.save(buf, format="PNG")

        photo_1 = SimpleUploadedFile(
            name="marmiteira_eletrica_termica_preta.png",
            content=buf.getvalue(),
            content_type="image/png",
        )
        invalid_file = SimpleUploadedFile(
            name="arquivo_invalido.txt",
            content=b"nao e imagem",
            content_type="text/plain",
        )

        summary = import_listings_from_photos(
            account=self.account,
            photo_files=[photo_1, invalid_file],
        )
        self.assertEqual(summary["imported"], 1)
        self.assertEqual(summary["invalid_rows"], 1)

        created = Listing.objects.get(pk=summary["created_listing_ids"][0])
        self.assertEqual(
            created.original_title,
            "Marmiteira Eletrica Termica Preta",
        )
        baseline = created.snapshots.filter(is_baseline=True).first()
        self.assertIsNotNone(baseline)
        self.assertIn("local_source_image_path", baseline.raw_item_json)

    def test_publish_window_methods_normal_and_overnight_and_task_deferral(
        self,
    ) -> None:
        """Item 33: valida is_within_publish_window (diurna e noturna), next_publish_window_start e adiamento em publish_proposal_task."""
        from datetime import datetime
        from django.utils import timezone
        from apps.catalog.tasks import publish_proposal_task
        from apps.governance.models import AuditEvent, AuditEventTypeChoices

        # 1. Janela desativada -> sempre True
        self.account.publish_window_enabled = False
        self.account.publish_window_start_hour = 8
        self.account.publish_window_end_hour = 21
        self.account.save()

        dt_3am = timezone.make_aware(datetime(2026, 5, 10, 3, 15, 0))
        dt_10am = timezone.make_aware(datetime(2026, 5, 10, 10, 30, 0))
        dt_22pm = timezone.make_aware(datetime(2026, 5, 10, 22, 45, 0))
        self.assertTrue(self.account.is_within_publish_window(now=dt_3am))

        # 2. Janela diurna normal (08h às 21h)
        self.account.publish_window_enabled = True
        self.account.save()
        self.assertFalse(self.account.is_within_publish_window(now=dt_3am))
        self.assertTrue(self.account.is_within_publish_window(now=dt_10am))
        self.assertFalse(self.account.is_within_publish_window(now=dt_22pm))

        next_from_3am = self.account.next_publish_window_start(now=dt_3am)
        self.assertEqual(next_from_3am.hour, 8)
        self.assertEqual(next_from_3am.minute, 0)
        self.assertEqual(next_from_3am.day, 10)

        next_from_22pm = self.account.next_publish_window_start(now=dt_22pm)
        self.assertEqual(next_from_22pm.hour, 8)
        self.assertEqual(next_from_22pm.day, 11)

        # 3. Janela noturna que cruza meia-noite (22h às 06h)
        self.account.publish_window_start_hour = 22
        self.account.publish_window_end_hour = 6
        self.account.save()
        self.assertTrue(self.account.is_within_publish_window(now=dt_22pm))
        self.assertTrue(self.account.is_within_publish_window(now=dt_3am))
        self.assertFalse(self.account.is_within_publish_window(now=dt_10am))

        # 4. Adiamento automático em publish_proposal_task quando fora da janela segura
        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB_WINDOW_33",
            sku_readonly="WD-WIN-33",
            original_title="Produto Janela Segura",
            status=ListingStatus.REVIEW,
        )
        snap = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={"id": "MLB_WINDOW_33", "title": "Produto Janela Segura"},
            raw_description_json={"plain_text": "Desc"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=snap,
            proposed_title="Produto Janela Segura Otimizado",
            proposed_description="Descrição otimizada",
            status=ProposalStatus.APPROVED,
        )

        # Simula Dry-Run inclui chave publish_window e cria AuditEvent DRY_RUN
        dry_info = simulate_proposal_patch(proposal)
        self.assertIn("publish_window", dry_info)
        self.assertTrue(dry_info["publish_window"]["enabled"])
        self.assertTrue(
            AuditEvent.objects.filter(
                listing=listing,
                proposal=proposal,
                event_type=AuditEventTypeChoices.DRY_RUN,
            ).exists()
        )

        with patch.object(
            MarketplaceAccount,
            "is_within_publish_window",
            return_value=False,
        ):
            res = publish_proposal_task(proposal.pk, apply_jitter=False)
            self.assertEqual(res["status"], "deferred_by_publish_window")
            self.assertEqual(res["proposal_id"], proposal.pk)
            self.assertTrue(
                AuditEvent.objects.filter(
                    listing=listing,
                    proposal=proposal,
                    event_type=AuditEventTypeChoices.WINDOW_DEFERRED,
                ).exists()
            )

    def test_verify_wedrop_integrity_ok_normal_stock_price_sync_vs_critical_drift_detection(
        self,
    ) -> None:
        """Item 33: Guardião WeDrop distingue atualização normal de preço/estoque (OK) de perda de SKU/variações (DRIFT_DETECTED)."""
        from apps.catalog.models import (
            WeDropCheckpointChoices,
            WeDropCheckStatusChoices,
        )
        from apps.catalog.services.guardian import verify_wedrop_integrity
        from apps.governance.models import AuditEvent, AuditEventTypeChoices

        listing = Listing.objects.create(
            account=self.account,
            external_id="MLB_GUARDIAN_33",
            sku_readonly="WD-GUARD-01",
            original_title="Teclado Mecânico Gamer",
            status=ListingStatus.PUBLISHED,
        )
        baseline = ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json={
                "id": "MLB_GUARDIAN_33",
                "title": "Teclado Mecânico Gamer",
                "price": 199.90,
                "available_quantity": 15,
                "seller_custom_field": "WD-GUARD-01",
                "attributes": [
                    {"id": "SELLER_SKU", "value_name": "WD-GUARD-01"},
                    {"id": "BRAND", "value_name": "Genérica"},
                ],
                "variations": [
                    {"id": 101, "seller_custom_field": "WD-GUARD-01-BLK"},
                ],
            },
            raw_description_json={"plain_text": "Teclado original"},
            category_attributes_json=[],
            is_baseline=True,
        )
        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=baseline,
            proposed_title="Teclado Mecânico Gamer Switch Blue ABNT2",
            proposed_description="Teclado otimizado",
            status=ProposalStatus.PUBLISHED,
        )

        # Caso 1: SKU e variações intactos, estoque mudou de 15 -> 9 e preço de 199.90 -> 209.90 (Sincronização normal WeDrop)
        mock_adapter_ok = MagicMock()
        mock_adapter_ok.get_listing_details.return_value = {
            "id": "MLB_GUARDIAN_33",
            "title": "Teclado Mecânico Gamer Switch Blue ABNT2",
            "price": 209.90,
            "available_quantity": 9,
            "seller_custom_field": "WD-GUARD-01",
            "attributes": [
                {"id": "SELLER_SKU", "value_name": "WD-GUARD-01"},
            ],
            "variations": [
                {"id": 101, "seller_custom_field": "WD-GUARD-01-BLK"},
            ],
        }

        check_ok = verify_wedrop_integrity(
            listing=listing,
            proposal=proposal,
            checkpoint=WeDropCheckpointChoices.AFTER_1H,
            adapter=mock_adapter_ok,
        )
        self.assertEqual(check_ok.status, WeDropCheckStatusChoices.OK)
        self.assertIn("Sincronização WeDrop ativa", check_ok.notes)
        self.assertIn("price", check_ok.diff_json["telemetry"])
        self.assertIn("available_quantity", check_ok.diff_json["telemetry"])
        self.assertTrue(
            AuditEvent.objects.filter(
                listing=listing,
                proposal=proposal,
                event_type=AuditEventTypeChoices.WEDROP_CHECK_OK,
            ).exists()
        )

        # Caso 2: Divergência crítica — SELLER_SKU removido e variação alterada
        mock_adapter_drift = MagicMock()
        mock_adapter_drift.get_listing_details.return_value = {
            "id": "MLB_GUARDIAN_33",
            "title": "Teclado Mecânico Gamer Switch Blue ABNT2",
            "price": 0,
            "available_quantity": 9,
            "seller_custom_field": "",
            "attributes": [],
            "variations": [],
        }

        check_drift = verify_wedrop_integrity(
            listing=listing,
            proposal=proposal,
            checkpoint=WeDropCheckpointChoices.AFTER_24H,
            adapter=mock_adapter_drift,
        )
        self.assertEqual(check_drift.status, WeDropCheckStatusChoices.DRIFT_DETECTED)
        self.assertIn("seller_custom_field", check_drift.diff_json["critical_drifts"])
        self.assertIn("SELLER_SKU", check_drift.diff_json["critical_drifts"])
        self.assertIn("variations", check_drift.diff_json["critical_drifts"])
        self.assertIn("price", check_drift.diff_json["critical_drifts"])
        self.assertTrue(
            AuditEvent.objects.filter(
                listing=listing,
                proposal=proposal,
                event_type=AuditEventTypeChoices.WEDROP_CHECK_ALERT,
                severity="critical",
            ).exists()
        )
