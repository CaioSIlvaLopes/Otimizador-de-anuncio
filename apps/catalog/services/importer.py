"""Serviço de importação em lote de anúncios via planilha CSV ou lote de fotos (Item 31)."""
import csv
import io
import re
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.files.storage import default_storage
from django.db import transaction

from apps.accounts_vault.models import MarketplaceAccount
from apps.catalog.management.commands.seed_mock_wedrop_listings import (
    MOCK_CATEGORY_ATTRIBUTES,
)
from apps.catalog.models import Listing, ListingSnapshot, ListingStatus
from apps.governance.models import AuditEventTypeChoices
from apps.governance.services.audit import record_audit_event

ALLOWED_IMAGE_EXTENSIONS: set[str] = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

SAMPLE_CSV_COLUMNS: list[str] = [
    "external_id",
    "sku_readonly",
    "title",
    "description",
    "sold_quantity",
    "image_filename",
]


def build_sample_import_csv() -> bytes:
    """
    Gera o arquivo CSV modelo em UTF-8 com BOM (utf-8-sig) para abrir sem erros de acentuação no Excel.
    """
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=",", lineterminator="\r\n")
    writer.writerow(SAMPLE_CSV_COLUMNS)
    writer.writerow(
        [
            "MLB9000001001",
            "WD-GARRAFA-500",
            "Garrafa Térmica Inox 500ml Digital Termômetro LED",
            (
                "Garrafa térmica em aço inox 304 com capacidade de 500 mL, "
                "tampa com visor LED de temperatura sensível ao toque e peneira infusora para chá."
            ),
            "0",
            "garrafa_inox_500ml.jpg",
        ]
    )
    writer.writerow(
        [
            "MLB9000001002",
            "WD-BALANCA-10KG",
            "Balança Digital Cozinha Alta Precisão 1g a 10kg",
            (
                "Balança eletrônica digital de precisão para cozinha e nutrição, "
                "capacidade de 1 g até 10 kg, função tara e visor LCD."
            ),
            "2",
            "balanca_cozinha_10kg.jpg",
        ]
    )
    return buf.getvalue().encode("utf-8-sig")


def _save_batch_image(uploaded_file: Any) -> dict[str, str]:
    """Salva uma foto enviada no lote em media/uploads/source/ e retorna metadados de vínculo."""
    raw_name = Path(str(getattr(uploaded_file, "name", "foto.jpg"))).name
    ext = Path(raw_name).suffix.lower() or ".jpg"
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        ext = ".jpg"
    stem = Path(raw_name).stem
    unique_rel = f"uploads/source/product_{uuid.uuid4().hex[:12]}{ext}"
    saved_rel = default_storage.save(unique_rel, uploaded_file)
    abs_path = str(Path(settings.MEDIA_ROOT) / saved_rel)
    media_url = default_storage.url(saved_rel)
    return {
        "filename_lower": raw_name.lower(),
        "stem_lower": stem.lower(),
        "stem_raw": stem,
        "abs_path": abs_path,
        "media_url": media_url,
    }


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """Decodifica bytes de CSV tentando UTF-8 (com/sem BOM) e fallback para Latin-1."""
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin-1", errors="replace")


def _detect_csv_delimiter(csv_text: str) -> str:
    """Detecta automaticamente o delimitador ',' ou ';' a partir do cabeçalho."""
    first_line = ""
    for line in csv_text.splitlines():
        if line.strip():
            first_line = line
            break
    if first_line.count(";") > first_line.count(","):
        return ";"
    return ","


def _match_uploaded_image(
    saved_images: list[dict[str, str]],
    image_filename: str,
    sku_readonly: str,
    external_id: str,
) -> dict[str, str] | None:
    """Vincula foto enviada pelo nome exato em image_filename ou pelo prefixo de SKU / external_id."""
    if not saved_images:
        return None

    target_file = Path(image_filename.strip()).name.lower() if image_filename else ""
    target_stem = Path(target_file).stem.lower() if target_file else ""
    sku_lower = sku_readonly.strip().lower()
    ext_lower = external_id.strip().lower()

    for img_meta in saved_images:
        fname = img_meta["filename_lower"]
        fstem = img_meta["stem_lower"]
        if target_file and (fname == target_file or fstem == target_stem):
            return img_meta
        if sku_lower and (fname.startswith(sku_lower) or fstem.startswith(sku_lower)):
            return img_meta
        if ext_lower and (fname.startswith(ext_lower) or fstem.startswith(ext_lower)):
            return img_meta

    return None


def _create_listing_with_baseline(
    account: MarketplaceAccount,
    external_id: str,
    sku_readonly: str,
    title: str,
    description: str,
    sold_quantity: int,
    matched_image: dict[str, str] | None = None,
    category_id: str = "MLB12345",
) -> Listing:
    """Cria atomicamente um Listing + ListingSnapshot(is_baseline=True) imutável."""
    local_img_abs = matched_image["abs_path"] if matched_image else ""
    local_img_url = matched_image["media_url"] if matched_image else ""

    pictures_list = (
        [{"url": local_img_url, "secure_url": local_img_url}]
        if local_img_url
        else []
    )
    raw_item_json: dict[str, Any] = {
        "id": external_id,
        "title": title[:255],
        "category_id": category_id,
        "seller_custom_field": sku_readonly,
        "sold_quantity": sold_quantity,
        "condition": "new",
        "status": "active",
        "pictures": pictures_list,
        "attributes": [
            {"id": "SELLER_SKU", "name": "SKU", "value_name": sku_readonly}
        ]
        if sku_readonly
        else [],
    }
    if local_img_abs:
        raw_item_json["local_source_image_path"] = local_img_abs
        raw_item_json["local_source_image_url"] = local_img_url

    with transaction.atomic():
        listing = Listing.objects.create(
            account=account,
            external_id=external_id[:100],
            category_id=category_id,
            sku_readonly=sku_readonly[:120],
            original_title=title[:255],
            marketplace_status="active",
            sold_quantity=max(0, int(sold_quantity or 0)),
            status=ListingStatus.DETECTED,
        )
        ListingSnapshot.objects.create(
            listing=listing,
            raw_item_json=raw_item_json,
            raw_description_json={"plain_text": description},
            category_attributes_json=MOCK_CATEGORY_ATTRIBUTES,
            is_baseline=True,
        )
    record_audit_event(
        listing=listing,
        event_type=AuditEventTypeChoices.DETECTED,
        summary=f"Anúncio {listing.external_id} importado em lote com Snapshot Baseline imutável.",
        metadata={
            "source": "batch_import",
            "sku_readonly": listing.sku_readonly,
            "sold_quantity": listing.sold_quantity,
        },
    )
    return listing


def import_listings_from_csv(
    account: MarketplaceAccount,
    csv_file: Any,
    uploaded_images: list[Any] | None = None,
) -> dict[str, Any]:
    """
    Importa múltiplos anúncios de uma planilha CSV (',' ou ';', UTF-8 ou Latin-1)
    vinculando fotos opcionais por image_filename, sku_readonly ou external_id.
    """
    raw_bytes = csv_file.read() if hasattr(csv_file, "read") else bytes(csv_file)
    if isinstance(raw_bytes, str):
        csv_text = raw_bytes
    else:
        csv_text = _decode_csv_bytes(raw_bytes)

    delimiter = _detect_csv_delimiter(csv_text)

    saved_images: list[dict[str, str]] = []
    for img_file in uploaded_images or []:
        ext = Path(str(getattr(img_file, "name", ""))).suffix.lower()
        if ext in ALLOWED_IMAGE_EXTENSIONS:
            saved_images.append(_save_batch_image(img_file))

    reader = csv.DictReader(io.StringIO(csv_text), delimiter=delimiter)

    imported_count = 0
    skipped_existing = 0
    invalid_rows = 0
    created_listing_ids: list[int] = []

    for row in reader:
        if not isinstance(row, dict):
            invalid_rows += 1
            continue

        norm_row: dict[str, str] = {
            str(k or "").strip().lower(): str(v or "").strip()
            for k, v in row.items()
            if k is not None
        }
        # Ignora linhas totalmente em branco
        if not any(norm_row.values()):
            continue

        title = norm_row.get("title") or norm_row.get("original_title") or ""
        if not title:
            invalid_rows += 1
            continue

        external_id = norm_row.get("external_id") or ""
        if not external_id:
            external_id = f"MLB_IMPORT_{uuid.uuid4().hex[:8].upper()}"

        if Listing.objects.filter(account=account, external_id=external_id).exists():
            skipped_existing += 1
            continue

        sku_readonly = norm_row.get("sku_readonly") or norm_row.get("sku") or ""
        description = norm_row.get("description") or norm_row.get("original_description") or ""
        raw_sold = norm_row.get("sold_quantity") or "0"
        sold_quantity = int(raw_sold) if raw_sold.isdigit() else 0
        image_filename = norm_row.get("image_filename") or ""

        matched_img = _match_uploaded_image(
            saved_images=saved_images,
            image_filename=image_filename,
            sku_readonly=sku_readonly,
            external_id=external_id,
        )

        listing = _create_listing_with_baseline(
            account=account,
            external_id=external_id,
            sku_readonly=sku_readonly,
            title=title,
            description=description,
            sold_quantity=sold_quantity,
            matched_image=matched_img,
        )
        imported_count += 1
        created_listing_ids.append(listing.pk)

    return {
        "imported": imported_count,
        "skipped_existing": skipped_existing,
        "invalid_rows": invalid_rows,
        "created_listing_ids": created_listing_ids,
    }


def derive_title_from_filename(filename: str) -> str:
    """Converte o nome do arquivo de imagem em um título inicial limpo e legível."""
    stem = Path(str(filename or "")).stem
    cleaned = re.sub(r"[_\-]+", " ", stem)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return "Produto Importado por Foto"
    if cleaned.islower():
        cleaned = cleaned.title()
    return cleaned[:255]


def import_listings_from_photos(
    account: MarketplaceAccount,
    photo_files: list[Any],
) -> dict[str, Any]:
    """
    Cria um Listing + ListingSnapshot(is_baseline=True) para cada foto válida enviada em lote ou pasta.
    """
    imported_count = 0
    invalid_rows = 0
    created_listing_ids: list[int] = []

    for idx, photo in enumerate(photo_files or [], start=1):
        raw_name = Path(str(getattr(photo, "name", ""))).name
        ext = Path(raw_name).suffix.lower()
        if not raw_name or ext not in ALLOWED_IMAGE_EXTENSIONS:
            invalid_rows += 1
            continue

        saved_meta = _save_batch_image(photo)
        title = derive_title_from_filename(raw_name)
        external_id = f"MLB_PHOTO_{uuid.uuid4().hex[:8].upper()}"
        sku_token = re.sub(r"[^A-Za-z0-9]+", "-", saved_meta["stem_raw"]).strip("-").upper()[:24]
        fallback_idx = f"{idx:03d}"
        sku_readonly = f"WD-{sku_token or fallback_idx}"

        listing = _create_listing_with_baseline(
            account=account,
            external_id=external_id,
            sku_readonly=sku_readonly,
            title=title,
            description=f"Anúncio criado a partir da imagem '{raw_name}'.",
            sold_quantity=0,
            matched_image=saved_meta,
        )
        imported_count += 1
        created_listing_ids.append(listing.pk)

    return {
        "imported": imported_count,
        "skipped_existing": 0,
        "invalid_rows": invalid_rows,
        "created_listing_ids": created_listing_ids,
    }
