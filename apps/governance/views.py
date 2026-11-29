"""Views do Painel Operacional Zero-Terminal e Zero-Admin (Dark Mode)."""
import json
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts_vault.models import (
    CardPaletteChoices,
    ChannelChoices,
    MarketplaceAccount,
)
from apps.agents.pipeline import (
    OptimizationPipelineService,
    evaluate_proposal_seo_metrics,
)
from apps.catalog.management.commands.seed_mock_wedrop_listings import (
    MOCK_CATEGORY_ATTRIBUTES,
)
from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
    WeDropCheckpointChoices,
    WeDropCheckStatusChoices,
    WeDropIntegrityCheck,
)
from apps.catalog.services.guardian import verify_wedrop_integrity
from apps.catalog.services.importer import (
    build_sample_import_csv,
    import_listings_from_csv,
    import_listings_from_photos,
)
from apps.catalog.services.publisher import publish_proposal, simulate_proposal_patch
from apps.catalog.services.rollback import rollback_listing_to_baseline
from apps.catalog.services.watcher import sync_account_listings
from apps.governance.defaults import DEFAULT_PROMPTS, upgrade_prompts_to_v2
from apps.governance.models import (
    AgentNameChoices,
    AuditEventTypeChoices,
    AuditSeverityChoices,
    DailyQuotaLog,
    PromptChannelChoices,
    PromptConfig,
)
from apps.governance.services.audit import record_audit_event
from apps.governance.services.diff import build_word_diff
from apps.marketplaces.autosuggest import extract_seed_query, fetch_ml_autosuggest
from apps.marketplaces.exceptions import (
    CircuitBreakerOpenError,
    DailyPatchQuotaExceededError,
    MarketplaceAPIError,
    WriteDisabledError,
)
from apps.marketplaces.sanitizer import FORBIDDEN_ATTRIBUTE_IDS
from apps.media_studio.models import (
    AudioTrack,
    ListingSourceImage,
    MediaAssetStatus,
    MediaAssetType,
    StudioPreset,
)
from apps.media_studio.services.exporter import build_proposal_kit_zip
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)


def dashboard_staff_required(
    view_func: Callable[..., HttpResponse],
) -> Callable[..., HttpResponse]:
    """Garante que apenas usuários staff autenticados acessem o painel, redirecionando para /dashboard/login/."""

    @wraps(view_func)
    def _wrapped_view(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated or not request.user.is_staff:
            login_url = reverse("dashboard:login")
            query = urlencode({"next": request.get_full_path()})
            return HttpResponseRedirect(f"{login_url}?{query}")
        return view_func(request, *args, **kwargs)

    return _wrapped_view


def _base_dashboard_context(active_nav: str = "queue") -> dict[str, Any]:
    """Contexto global compartilhado pela Sidebar e Topbar de todas as telas do /dashboard/."""
    return {
        "active_nav": active_nav,
        "marketplace_write_enabled": bool(
            getattr(settings, "MARKETPLACE_WRITE_ENABLED", False)
        ),
        "sidebar_pending_count": OptimizationProposal.objects.filter(
            status=ProposalStatus.PENDING_REVIEW
        ).count(),
    }


def _save_uploaded_source_image(uploaded_file: Any) -> tuple[str, str]:
    """Salva uma foto enviada pelo navegador em media/uploads/source/ e retorna (abs_path, media_url)."""
    ext = Path(uploaded_file.name).suffix.lower() or ".jpg"
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        ext = ".jpg"
    unique_name = f"uploads/source/product_{uuid.uuid4().hex[:12]}{ext}"
    saved_rel_path = default_storage.save(unique_name, uploaded_file)
    abs_path = str(Path(settings.MEDIA_ROOT) / saved_rel_path)
    media_url = default_storage.url(saved_rel_path)
    return abs_path, media_url


def _save_uploaded_bgm_file(uploaded_file: Any) -> tuple[str, str]:
    """Salva uma trilha sonora (MP3/WAV) enviada pelo navegador em media/uploads/bgm/."""
    ext = Path(uploaded_file.name).suffix.lower() or ".mp3"
    if ext not in {".mp3", ".wav", ".m4a", ".ogg"}:
        ext = ".mp3"
    unique_name = f"uploads/bgm/bgm_{uuid.uuid4().hex[:12]}{ext}"
    saved_rel_path = default_storage.save(unique_name, uploaded_file)
    abs_path = str(Path(settings.MEDIA_ROOT) / saved_rel_path)
    media_url = default_storage.url(saved_rel_path)
    return abs_path, media_url


def _parse_forbidden_terms_lines(raw_text: str) -> list[str]:
    """Converte textarea (1 termo por linha) em lista JSON limpa sem linhas vazias ou duplicatas."""
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for line in (raw_text or "").splitlines():
        term = line.strip()
        if not term:
            continue
        key = term.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            cleaned.append(term)
    return cleaned


def _extract_edited_attributes_from_post(
    request: HttpRequest,
    fallback_attributes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reconstrói a lista de atributos editados no formulário garantindo exclusão de SELLER_SKU."""
    attr_ids = request.POST.getlist("attr_id")
    attr_names = request.POST.getlist("attr_name")
    attr_values = request.POST.getlist("attr_value")
    attr_evidences = request.POST.getlist("attr_evidence")

    if not attr_ids:
        return fallback_attributes

    updated: list[dict[str, Any]] = []
    for idx, raw_id in enumerate(attr_ids):
        attr_id = str(raw_id or "").strip()
        if not attr_id or attr_id.upper() in FORBIDDEN_ATTRIBUTE_IDS:
            continue
        name = (
            str(attr_names[idx]).strip()
            if idx < len(attr_names)
            else attr_id
        )
        value_name = (
            str(attr_values[idx]).strip()
            if idx < len(attr_values)
            else ""
        )
        evidence = (
            str(attr_evidences[idx]).strip()
            if idx < len(attr_evidences)
            else "Editado manualmente pelo revisor"
        )
        if not value_name:
            continue
        updated.append(
            {
                "id": attr_id,
                "name": name,
                "value_name": value_name,
                "source_evidence": evidence,
            }
        )
    return updated


def _apply_edits_from_post(
    request: HttpRequest,
    proposal: OptimizationProposal,
) -> None:
    """Atualiza título, descrição, atributos, card_highlights e video_script se presentes no POST."""
    if "proposed_title" in request.POST:
        proposal.proposed_title = request.POST.get("proposed_title", "").strip()[:255]
    if "proposed_description" in request.POST:
        proposal.proposed_description = request.POST.get(
            "proposed_description", ""
        ).strip()
    if "attr_id" in request.POST:
        proposal.proposed_attributes_json = _extract_edited_attributes_from_post(
            request,
            proposal.proposed_attributes_json or [],
        )
    if "card_highlight" in request.POST:
        raw_highlights = request.POST.getlist("card_highlight")
        proposal.card_highlights_json = [
            str(h).strip()
            for h in raw_highlights
            if h is not None and str(h).strip()
        ]
    if (
        "video_hook" in request.POST
        or "video_scenes" in request.POST
        or "video_cta" in request.POST
    ):
        current_script = (
            dict(proposal.video_script_json)
            if isinstance(proposal.video_script_json, dict)
            else {}
        )
        if "video_hook" in request.POST:
            current_script["hook"] = request.POST.get("video_hook", "").strip()
        if "video_scenes" in request.POST:
            raw_scenes = request.POST.get("video_scenes", "")
            current_script["scenes"] = [
                line.strip()
                for line in raw_scenes.splitlines()
                if line.strip()
            ]
        if "video_cta" in request.POST:
            current_script["cta"] = request.POST.get("video_cta", "").strip()
        proposal.video_script_json = current_script


@require_http_methods(["GET", "POST"])
def dashboard_login(request: HttpRequest) -> HttpResponse:
    """Tela própria de Login Dark Mode (/dashboard/login/) sem depender de /admin/login/."""
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("dashboard:queue")

    next_url = (
        request.GET.get("next")
        or request.POST.get("next")
        or reverse("dashboard:queue")
    )
    error_message = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active and user.is_staff:
            auth_login(request, user)
            if not str(next_url).startswith("/"):
                next_url = reverse("dashboard:queue")
            return HttpResponseRedirect(next_url)
        error_message = (
            "Credenciais inválidas ou usuário sem permissão de operador (staff)."
        )

    return render(
        request,
        "dashboard/login.html",
        {
            "next": next_url,
            "error_message": error_message,
            "marketplace_write_enabled": bool(
                getattr(settings, "MARKETPLACE_WRITE_ENABLED", False)
            ),
        },
    )


@require_http_methods(["GET", "POST"])
def dashboard_logout(request: HttpRequest) -> HttpResponse:
    """Encerra a sessão do operador e redireciona para /dashboard/login/."""
    auth_logout(request)
    return redirect("dashboard:login")


@dashboard_staff_required
@require_GET
def dashboard_queue(request: HttpRequest) -> HttpResponse:
    """Tela 1: Fila de Revisão com KPIs operacionais, filtros e listagem de propostas."""
    proposals_qs = OptimizationProposal.objects.select_related(
        "listing",
        "listing__account",
    ).order_by("-created_at")

    selected_account = request.GET.get("account", "").strip()
    selected_channel = request.GET.get("channel", "").strip()
    selected_status = request.GET.get("status", "").strip()

    if selected_account.isdigit():
        proposals_qs = proposals_qs.filter(listing__account_id=int(selected_account))
    if selected_channel:
        proposals_qs = proposals_qs.filter(listing__account__channel=selected_channel)
    if selected_status:
        proposals_qs = proposals_qs.filter(status=selected_status)

    quota_today = DailyQuotaLog.get_today()
    daily_token_limit = int(getattr(settings, "DAILY_LLM_TOKEN_LIMIT", 500000))

    kpi = {
        "pending_review_count": OptimizationProposal.objects.filter(
            status=ProposalStatus.PENDING_REVIEW
        ).count(),
        "approved_count": OptimizationProposal.objects.filter(
            status=ProposalStatus.APPROVED
        ).count(),
        "published_count": OptimizationProposal.objects.filter(
            status=ProposalStatus.PUBLISHED
        ).count(),
        "tokens_today": quota_today.total_llm_tokens,
        "daily_token_limit": daily_token_limit,
        "circuit_breaker_accounts_count": MarketplaceAccount.objects.filter(
            is_paused_by_circuit_breaker=True
        ).count(),
    }

    context = {
        **_base_dashboard_context(active_nav="queue"),
        "kpi": kpi,
        "proposals": proposals_qs[:100],
        "accounts": MarketplaceAccount.objects.all().order_by("name"),
        "channel_choices": ChannelChoices.choices,
        "status_choices": ProposalStatus.choices,
        "selected_account": selected_account,
        "selected_channel": selected_channel,
        "selected_status": selected_status,
    }
    return render(request, "dashboard/queue.html", context)


@dashboard_staff_required
@require_GET
def catalog_list(request: HttpRequest) -> HttpResponse:
    """Tela Catálogo & Laboratório de Produtos: listagem, busca, filtros e disparo de IA em 1 clique."""
    listings_qs = (
        Listing.objects.select_related("account")
        .prefetch_related("proposals", "snapshots")
        .order_by("-created_at")
    )

    search_query = request.GET.get("q", "").strip()
    selected_account = request.GET.get("account", "").strip()
    selected_status = request.GET.get("status", "").strip()

    if search_query:
        listings_qs = listings_qs.filter(
            Q(original_title__icontains=search_query)
            | Q(external_id__icontains=search_query)
            | Q(sku_readonly__icontains=search_query)
        )
    if selected_account.isdigit():
        listings_qs = listings_qs.filter(account_id=int(selected_account))
    if selected_status:
        listings_qs = listings_qs.filter(status=selected_status)

    listing_rows: list[dict[str, Any]] = []
    for item in listings_qs[:100]:
        proposals = list(item.proposals.all())
        latest_proposal = proposals[0] if proposals else None
        baseline = next((s for s in item.snapshots.all() if s.is_baseline), None)
        thumb_url = ""
        if baseline and isinstance(baseline.raw_item_json, dict):
            thumb_url = str(
                baseline.raw_item_json.get("local_source_image_url")
                or baseline.raw_item_json.get("thumbnail")
                or ""
            )
            if not thumb_url:
                pics = baseline.raw_item_json.get("pictures") or []
                if isinstance(pics, list) and pics and isinstance(pics[0], dict):
                    thumb_url = str(
                        pics[0].get("secure_url") or pics[0].get("url") or ""
                    )
        listing_rows.append(
            {
                "listing": item,
                "latest_proposal": latest_proposal,
                "proposals_count": len(proposals),
                "thumb_url": thumb_url,
            }
        )

    context = {
        **_base_dashboard_context(active_nav="catalog"),
        "listing_rows": listing_rows,
        "accounts": MarketplaceAccount.objects.all().order_by("name"),
        "status_choices": ListingStatus.choices,
        "search_query": search_query,
        "selected_account": selected_account,
        "selected_status": selected_status,
    }
    return render(request, "dashboard/catalog.html", context)


@dashboard_staff_required
@require_http_methods(["GET", "POST"])
def catalog_create_listing(request: HttpRequest) -> HttpResponse:
    """Cadastra um produto/anúncio real ou de teste com upload de foto direto no navegador."""
    if not MarketplaceAccount.objects.exists():
        MarketplaceAccount.objects.create(
            name="ML Sandbox (Local)",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="LOCAL_SANDBOX_SELLER",
            is_active=True,
        )

    accounts = MarketplaceAccount.objects.all().order_by("name")

    if request.method == "POST":
        account_id = request.POST.get("account_id", "").strip()
        account = (
            MarketplaceAccount.objects.filter(pk=int(account_id)).first()
            if account_id.isdigit()
            else accounts.first()
        )
        if account is None:
            account = MarketplaceAccount.objects.create(
                name="ML Sandbox (Local)",
                channel=ChannelChoices.MERCADO_LIVRE,
                seller_id="LOCAL_SANDBOX_SELLER",
                is_active=True,
            )

        external_id = request.POST.get("external_id", "").strip()
        if not external_id:
            next_num = Listing.objects.count() + 1
            external_id = f"MLB_LOCAL_{next_num:04d}"

        sku_readonly = request.POST.get("sku_readonly", "").strip()
        category_id = request.POST.get("category_id", "MLB12345").strip() or "MLB12345"
        raw_sold = request.POST.get("sold_quantity", "0").strip()
        sold_quantity = int(raw_sold) if raw_sold.isdigit() else 0
        original_title = request.POST.get("original_title", "").strip()[:255]
        original_description = request.POST.get("original_description", "").strip()
        run_ai_now = request.POST.get("run_ai_now") in ("on", "true", "1")

        if not original_title:
            messages.error(request, "O Título Original do anúncio é obrigatório.")
            return render(
                request,
                "dashboard/catalog_new.html",
                {
                    **_base_dashboard_context(active_nav="catalog"),
                    "accounts": accounts,
                },
            )

        local_img_abs = ""
        local_img_url = ""
        uploaded_img = request.FILES.get("source_image")
        if uploaded_img:
            local_img_abs, local_img_url = _save_uploaded_source_image(uploaded_img)

        pictures_list = (
            [{"url": local_img_url, "secure_url": local_img_url}]
            if local_img_url
            else []
        )
        raw_item_json: dict[str, Any] = {
            "id": external_id,
            "title": original_title,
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
            listing, _ = Listing.objects.update_or_create(
                account=account,
                external_id=external_id,
                defaults={
                    "category_id": category_id,
                    "sku_readonly": sku_readonly,
                    "original_title": original_title,
                    "marketplace_status": "active",
                    "sold_quantity": sold_quantity,
                    "status": ListingStatus.DETECTED,
                },
            )
            baseline = listing.snapshots.filter(is_baseline=True).first()
            if baseline is None:
                baseline = ListingSnapshot.objects.create(
                    listing=listing,
                    raw_item_json=raw_item_json,
                    raw_description_json={"plain_text": original_description},
                    category_attributes_json=MOCK_CATEGORY_ATTRIBUTES,
                    is_baseline=True,
                )

        record_audit_event(
            listing=listing,
            actor=request.user,
            event_type=AuditEventTypeChoices.DETECTED,
            summary=f"Anúncio {listing.external_id} cadastrado manualmente com Snapshot Baseline imutável.",
            metadata={
                "source": "manual_form",
                "sku_readonly": sku_readonly,
                "sold_quantity": sold_quantity,
            },
        )

        if run_ai_now:
            try:
                listing.status = ListingStatus.PROCESSING
                listing.save(update_fields=["status", "updated_at"])
                proposal = OptimizationPipelineService.run_for_listing(listing=listing)
                messages.success(
                    request,
                    f"Anúncio {listing.external_id} cadastrado e otimizado pelos 4 sub-agentes com sucesso!",
                )
                return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)
            except Exception as exc:
                listing.status = ListingStatus.FAILED
                listing.save(update_fields=["status", "updated_at"])
                messages.warning(
                    request,
                    f"Anúncio {listing.external_id} cadastrado, mas a chamada da IA falhou: {exc}",
                )
                return redirect("dashboard:catalog_list")

        messages.success(
            request,
            f"Anúncio {listing.external_id} cadastrado com Snapshot Baseline imutável.",
        )
        return redirect("dashboard:catalog_list")

    return render(
        request,
        "dashboard/catalog_new.html",
        {
            **_base_dashboard_context(active_nav="catalog"),
            "accounts": accounts,
        },
    )


@dashboard_staff_required
@require_POST
def catalog_optimize_listing(request: HttpRequest, listing_id: int) -> HttpResponse:
    """Dispara os 4 sub-agentes de IA para um Listing direto pelo navegador e abre a proposta gerada."""
    listing = get_object_or_404(Listing, pk=listing_id)
    listing.status = ListingStatus.PROCESSING
    listing.save(update_fields=["status", "updated_at"])

    try:
        proposal = OptimizationPipelineService.run_for_listing(listing=listing)
        messages.success(
            request,
            f"Nova Proposta #{proposal.pk} gerada pelos 4 sub-agentes (Score: {proposal.confidence_score}/100)!",
        )
        return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)
    except Exception as exc:
        listing.status = ListingStatus.FAILED
        listing.save(update_fields=["status", "updated_at"])
        messages.error(
            request,
            f"Falha ao executar sub-agentes de IA para {listing.external_id}: {exc}",
        )
        latest = listing.proposals.order_by("-created_at").first()
        if latest:
            return redirect("dashboard:proposal_detail", proposal_id=latest.pk)
        return redirect("dashboard:catalog_list")


@dashboard_staff_required
@require_POST
def proposals_bulk_action(request: HttpRequest) -> HttpResponse:
    """Executa ações em lote na Fila de Revisão (aprovar, aprovar seguras >= 90, rejeitar, gerar mídia)."""
    raw_ids = request.POST.getlist("proposal_ids")
    proposal_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
    bulk_action = (
        request.POST.get("bulk_action")
        or request.POST.get("action")
        or ""
    ).strip()

    if not proposal_ids:
        messages.warning(
            request,
            "Selecione ao menos uma proposta na tabela para executar uma ação em lote.",
        )
        return redirect("dashboard:queue")

    proposals = list(
        OptimizationProposal.objects.select_related(
            "listing",
            "baseline_snapshot",
        ).filter(pk__in=proposal_ids)
    )
    now_iso = timezone.now().isoformat()
    reviewer_name = request.user.username or "staff"

    if bulk_action == "approve_selected":
        approved_count = 0
        for prop in proposals:
            if prop.status == ProposalStatus.PUBLISHED:
                continue
            prop.status = ProposalStatus.APPROVED
            prop.media_assets_json = {
                **(prop.media_assets_json or {}),
                "reviewed_by": reviewer_name,
                "reviewed_at": now_iso,
            }
            prop.save(update_fields=["status", "media_assets_json", "updated_at"])
            record_audit_event(
                listing=prop.listing,
                proposal=prop,
                actor=request.user,
                event_type=AuditEventTypeChoices.APPROVED,
                summary=f"Proposta #{prop.pk} aprovada em lote por {reviewer_name}.",
                metadata={"bulk_action": "approve_selected"},
            )
            approved_count += 1
        messages.success(
            request,
            f"Ação em lote concluída: {approved_count} proposta(s) marcada(s) como APROVADA(S).",
        )

    elif bulk_action == "approve_safe_90":
        approved_count = 0
        skipped_count = 0
        for prop in proposals:
            warnings_list = (
                prop.auditor_warnings
                if isinstance(prop.auditor_warnings, list)
                else []
            )
            is_safe = (
                prop.status != ProposalStatus.PUBLISHED
                and int(prop.confidence_score or 0) >= 90
                and len(warnings_list) == 0
            )
            if is_safe:
                prop.status = ProposalStatus.APPROVED
                prop.media_assets_json = {
                    **(prop.media_assets_json or {}),
                    "reviewed_by": reviewer_name,
                    "reviewed_at": now_iso,
                }
                prop.save(update_fields=["status", "media_assets_json", "updated_at"])
                record_audit_event(
                    listing=prop.listing,
                    proposal=prop,
                    actor=request.user,
                    event_type=AuditEventTypeChoices.APPROVED,
                    summary=(
                        f"Proposta #{prop.pk} aprovada em lote (Nota {prop.confidence_score}/100, 0 alertas) "
                        f"por {reviewer_name}."
                    ),
                    metadata={
                        "bulk_action": "approve_safe_90",
                        "confidence_score": prop.confidence_score,
                    },
                )
                approved_count += 1
            else:
                skipped_count += 1
        messages.success(
            request,
            f"Aprovação Segura (Nota >= 90 e 0 alertas): {approved_count} aprovada(s), "
            f"{skipped_count} pulada(s) por terem alertas ou nota < 90.",
        )

    elif bulk_action == "reject_selected":
        rejected_count = 0
        for prop in proposals:
            if prop.status == ProposalStatus.PUBLISHED:
                continue
            prop.status = ProposalStatus.REJECTED
            prop.media_assets_json = {
                **(prop.media_assets_json or {}),
                "reviewed_by": reviewer_name,
                "reviewed_at": now_iso,
            }
            prop.save(update_fields=["status", "media_assets_json", "updated_at"])
            record_audit_event(
                listing=prop.listing,
                proposal=prop,
                actor=request.user,
                event_type=AuditEventTypeChoices.REJECTED,
                severity=AuditSeverityChoices.WARNING,
                summary=f"Proposta #{prop.pk} rejeitada em lote por {reviewer_name}.",
                metadata={"bulk_action": "reject_selected"},
            )
            rejected_count += 1
        messages.warning(
            request,
            f"Ação em lote concluída: {rejected_count} proposta(s) marcada(s) como REJEITADA(S).",
        )

    elif bulk_action == "generate_images_selected":
        generated_count = 0
        failed_count = 0
        for prop in proposals:
            try:
                generate_images_for_proposal(
                    proposal=prop,
                    use_sample_image=True,
                )
                generated_count += 1
            except Exception:
                failed_count += 1
        messages.success(
            request,
            f"Estúdio de Mídia em Lote: {generated_count} gerada(s) com sucesso, {failed_count} falha(s).",
        )

    else:
        messages.warning(request, "Ação em lote inválida ou não selecionada.")

    return redirect("dashboard:queue")


@dashboard_staff_required
@require_POST
def catalog_bulk_action(request: HttpRequest) -> HttpResponse:
    """Executa otimização com IA em lote para múltiplos Listings selecionados no Catálogo."""
    raw_ids = request.POST.getlist("listing_ids")
    listing_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
    bulk_action = (
        request.POST.get("bulk_action")
        or request.POST.get("action")
        or "optimize_selected"
    ).strip()

    if not listing_ids:
        messages.warning(
            request,
            "Selecione ao menos um produto no catálogo para executar a otimização em lote.",
        )
        return redirect("dashboard:catalog_list")

    listings = list(
        Listing.objects.select_related("account").filter(pk__in=listing_ids)
    )

    if bulk_action == "optimize_selected":
        success_count = 0
        failed_count = 0
        for item in listings:
            try:
                item.status = ListingStatus.PROCESSING
                item.save(update_fields=["status", "updated_at"])
                OptimizationPipelineService.run_for_listing(listing=item)
                success_count += 1
            except Exception:
                item.status = ListingStatus.FAILED
                item.save(update_fields=["status", "updated_at"])
                failed_count += 1
        messages.success(
            request,
            f"Otimização IA em Lote concluída: {success_count} anúncio(s) otimizado(s), {failed_count} falha(s).",
        )
    else:
        messages.warning(request, "Ação em lote do catálogo não reconhecida.")

    return redirect("dashboard:catalog_list")


@dashboard_staff_required
@require_GET
def catalog_import_sample_csv(request: HttpRequest) -> HttpResponse:
    """Fornece download do arquivo modelo_importacao_produtos.csv (UTF-8 com BOM)."""
    csv_bytes = build_sample_import_csv()
    response = HttpResponse(csv_bytes, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        'attachment; filename="modelo_importacao_produtos.csv"'
    )
    return response


@dashboard_staff_required
@require_http_methods(["GET", "POST"])
def catalog_import_listings(request: HttpRequest) -> HttpResponse:
    """Tela e processamento de importação em lote via Planilha CSV + Fotos ou Pasta de Fotos."""
    if not MarketplaceAccount.objects.exists():
        MarketplaceAccount.objects.create(
            name="ML Sandbox (Local)",
            channel=ChannelChoices.MERCADO_LIVRE,
            seller_id="LOCAL_SANDBOX_SELLER",
            is_active=True,
        )

    accounts = MarketplaceAccount.objects.all().order_by("name")

    if request.method == "POST":
        account_id = request.POST.get("account_id", "").strip()
        account = (
            MarketplaceAccount.objects.filter(pk=int(account_id)).first()
            if account_id.isdigit()
            else accounts.first()
        )
        if account is None:
            account = accounts.first()

        import_mode = request.POST.get("import_mode", "csv").strip().lower()

        if import_mode == "photos":
            photo_batch = (
                request.FILES.getlist("photo_batch")
                or request.FILES.getlist("images")
            )
            if not photo_batch:
                messages.error(
                    request,
                    "Selecione ao menos uma imagem válida (.jpg, .png, .webp) para importar por fotos.",
                )
                return render(
                    request,
                    "dashboard/catalog_import.html",
                    {
                        **_base_dashboard_context(active_nav="catalog"),
                        "accounts": accounts,
                    },
                )
            summary = import_listings_from_photos(
                account=account,
                photo_files=photo_batch,
            )
            messages.success(
                request,
                f"Importação por Fotos concluída: {summary['imported']} produto(s) importado(s), "
                f"{summary['skipped_existing']} já existente(s) ignorado(s), "
                f"{summary['invalid_rows']} arquivo(s) inválido(s).",
            )
            return redirect("dashboard:catalog_list")

        # Modo padrão: Planilha CSV + Fotos opcionais
        csv_file = request.FILES.get("csv_file")
        if csv_file is None:
            messages.error(
                request,
                "Envie um arquivo .CSV válido para executar a importação por planilha.",
            )
            return render(
                request,
                "dashboard/catalog_import.html",
                {
                    **_base_dashboard_context(active_nav="catalog"),
                    "accounts": accounts,
                },
            )

        uploaded_images = request.FILES.getlist("images")
        summary = import_listings_from_csv(
            account=account,
            csv_file=csv_file,
            uploaded_images=uploaded_images,
        )
        messages.success(
            request,
            f"Importação CSV concluída: {summary['imported']} produto(s) importado(s), "
            f"{summary['skipped_existing']} já existente(s) ignorado(s), "
            f"{summary['invalid_rows']} linha(s) inválida(s).",
        )
        return redirect("dashboard:catalog_list")

    return render(
        request,
        "dashboard/catalog_import.html",
        {
            **_base_dashboard_context(active_nav="catalog"),
            "accounts": accounts,
        },
    )


@dashboard_staff_required
@require_POST
def proposal_source_photos_upload(
    request: HttpRequest,
    proposal_id: int,
) -> HttpResponse:
    """Recebe upload de 1 ou múltiplas fotos fonte para o Banco de Fotos do Produto (ListingSourceImage)."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related("listing"),
        pk=proposal_id,
    )
    listing = proposal.listing
    uploaded_files = (
        request.FILES.getlist("source_photos")
        or request.FILES.getlist("source_photo")
    )
    label = request.POST.get("label", "").strip()[:80]
    mark_primary = request.POST.get("is_primary") in ("on", "true", "1")

    if not uploaded_files:
        messages.warning(
            request,
            "Selecione ao menos uma imagem para adicionar ao Banco de Fotos do produto.",
        )
        return redirect(
            f"{reverse('dashboard:proposal_detail', args=[proposal.pk])}#sec-media-studio"
        )

    existing_count = listing.source_images.count()
    if mark_primary:
        listing.source_images.update(is_primary=False)

    created_count = 0
    for idx, img_file in enumerate(uploaded_files):
        is_first_primary = (idx == 0) and (mark_primary or existing_count == 0)
        item_label = label or Path(str(getattr(img_file, "name", "Foto"))).stem[:80]
        ListingSourceImage.objects.create(
            listing=listing,
            image=img_file,
            label=item_label,
            is_primary=is_first_primary,
        )
        created_count += 1

    messages.success(
        request,
        f"{created_count} foto(s) adicionada(s) ao Banco de Fotos do anúncio {listing.external_id}!",
    )
    return redirect(
        f"{reverse('dashboard:proposal_detail', args=[proposal.pk])}#sec-media-studio"
    )


@dashboard_staff_required
@require_POST
def proposal_source_photo_delete(
    request: HttpRequest,
    proposal_id: int,
    photo_id: int,
) -> HttpResponse:
    """Remove uma foto fonte do Banco de Fotos garantindo vínculo com proposal.listing."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related("listing"),
        pk=proposal_id,
    )
    photo = get_object_or_404(
        ListingSourceImage,
        pk=photo_id,
        listing=proposal.listing,
    )
    photo_label = photo.label or f"#{photo.pk}"
    photo.delete()
    messages.info(
        request,
        f"Foto '{photo_label}' removida do Banco de Fotos do produto.",
    )
    return redirect(
        f"{reverse('dashboard:proposal_detail', args=[proposal.pk])}#sec-media-studio"
    )


@dashboard_staff_required
@require_POST
def studio_preset_save(request: HttpRequest) -> HttpResponse:
    """Salva ou atualiza um StudioPreset reutilizável de configurações de Capa, Cards e Vídeos."""
    name = request.POST.get("name", "").strip()[:80]
    proposal_id_raw = request.POST.get("proposal_id", "").strip()
    redirect_url = (
        f"{reverse('dashboard:proposal_detail', args=[int(proposal_id_raw)])}#sec-media-studio"
        if proposal_id_raw.isdigit()
        else reverse("dashboard:queue")
    )

    if not name:
        messages.error(request, "Informe um nome para salvar o Preset de Estúdio.")
        return redirect(redirect_url)

    card_theme = request.POST.get("card_theme", "mp072_light").strip() or "mp072_light"
    rembg_model = request.POST.get("rembg_model", "silueta").strip() or "silueta"
    add_contact_shadow = request.POST.get("add_contact_shadow", "1") in (
        "on",
        "true",
        "1",
    )
    tts_voice = (
        request.POST.get("tts_voice")
        or request.POST.get("voice")
        or "pt-BR-FranciscaNeural"
    ).strip()
    tts_rate = (
        request.POST.get("tts_rate")
        or request.POST.get("rate")
        or "+8%"
    ).strip()
    motion_style = request.POST.get("motion_style", "ken_burns").strip() or "ken_burns"

    raw_vol = request.POST.get("bgm_volume", "0.12").strip()
    try:
        bgm_volume = max(0.05, min(0.30, float(raw_vol)))
    except ValueError:
        bgm_volume = 0.12

    bgm_track_id_raw = request.POST.get("bgm_track_id", "").strip()
    bgm_track = (
        AudioTrack.objects.filter(pk=int(bgm_track_id_raw)).first()
        if bgm_track_id_raw.isdigit()
        else None
    )

    preset, created = StudioPreset.objects.update_or_create(
        name=name,
        defaults={
            "card_theme": card_theme,
            "rembg_model": rembg_model,
            "add_contact_shadow": add_contact_shadow,
            "tts_voice": tts_voice,
            "tts_rate": tts_rate,
            "motion_style": motion_style,
            "bgm_track": bgm_track,
            "bgm_volume": bgm_volume,
        },
    )
    verb = "criado" if created else "atualizado"
    messages.success(
        request,
        f"Preset de Estúdio '{preset.name}' {verb} com sucesso!",
    )
    return redirect(redirect_url)


@dashboard_staff_required
@require_POST
def studio_preset_delete(request: HttpRequest, preset_id: int) -> HttpResponse:
    """Exclui um StudioPreset salvo."""
    preset = get_object_or_404(StudioPreset, pk=preset_id)
    preset_name = preset.name
    preset.delete()

    proposal_id_raw = (
        request.POST.get("proposal_id")
        or request.GET.get("proposal_id")
        or ""
    ).strip()
    redirect_url = (
        f"{reverse('dashboard:proposal_detail', args=[int(proposal_id_raw)])}#sec-media-studio"
        if proposal_id_raw.isdigit()
        else reverse("dashboard:queue")
    )
    messages.info(request, f"Preset de Estúdio '{preset_name}' removido.")
    return redirect(redirect_url)


def _resolve_slot_image_map_from_post(
    request: HttpRequest,
    proposal: OptimizationProposal,
) -> dict[str, str]:
    """Mapeia selects de fotos específicas por peça (ID de ListingSourceImage ou path) para caminhos em disco."""
    field_to_asset: list[tuple[str, str]] = [
        ("slot_cover_photo", MediaAssetType.WHITE_BG_COVER),
        ("slot_benefits_photo", MediaAssetType.INFO_CARD_BENEFITS),
        ("slot_specs_photo", MediaAssetType.INFO_CARD_SPECS),
        ("slot_package_photo", MediaAssetType.INFO_CARD_PACKAGE),
        ("slot_compat_photo", MediaAssetType.INFO_CARD_COMPATIBILITY),
    ]
    source_imgs_by_id = {
        str(img.pk): img
        for img in proposal.listing.source_images.all()
        if img.image
    }
    slot_map: dict[str, str] = {}
    for post_key, asset_type in field_to_asset:
        raw_val = (
            request.POST.get(post_key)
            or request.POST.get(f"{post_key}_id")
            or ""
        ).strip()
        if not raw_val:
            continue
        if raw_val in source_imgs_by_id:
            try:
                img_path = source_imgs_by_id[raw_val].image.path
                if Path(img_path).exists():
                    slot_map[asset_type] = img_path
            except Exception:
                continue
        elif Path(raw_val).exists() and Path(raw_val).is_file():
            slot_map[asset_type] = raw_val
    return slot_map


@dashboard_staff_required
@require_POST
def proposal_generate_images(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Recebe upload opcional de foto real, fotos por peça, tema/modelo/sombra e gera Capa 1200x1200 + 4 Cards."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related(
            "listing",
            "listing__account",
            "baseline_snapshot",
        ),
        pk=proposal_id,
    )

    _apply_edits_from_post(request, proposal)
    proposal.save(
        update_fields=[
            "proposed_title",
            "proposed_description",
            "proposed_attributes_json",
            "card_highlights_json",
            "video_script_json",
            "updated_at",
        ]
    )

    source_image_path: str | None = None
    uploaded_img = request.FILES.get("source_image")
    if uploaded_img:
        abs_path, media_url = _save_uploaded_source_image(uploaded_img)
        source_image_path = abs_path
        proposal.media_assets_json = {
            **(proposal.media_assets_json or {}),
            "uploaded_source_image_path": abs_path,
            "uploaded_source_image_url": media_url,
        }
        proposal.save(update_fields=["media_assets_json", "updated_at"])
    elif isinstance(proposal.media_assets_json, dict) and proposal.media_assets_json.get(
        "uploaded_source_image_path"
    ):
        candidate_path = str(proposal.media_assets_json["uploaded_source_image_path"])
        if Path(candidate_path).exists():
            source_image_path = candidate_path

    default_palette = getattr(proposal.listing.account, "card_palette", "light") or "light"
    card_theme = request.POST.get("card_theme", "").strip() or default_palette
    rembg_model = request.POST.get("rembg_model", "").strip() or None
    if "shadow_form_present" in request.POST:
        add_contact_shadow = request.POST.get("add_contact_shadow") in (
            "on",
            "true",
            "1",
        )
    else:
        add_contact_shadow = request.POST.get("add_contact_shadow", "1") in (
            "on",
            "true",
            "1",
        )

    slot_image_map = _resolve_slot_image_map_from_post(request, proposal)

    try:
        assets = generate_images_for_proposal(
            proposal=proposal,
            source_image_path=source_image_path,
            use_sample_image=True,
            card_theme=card_theme,
            rembg_model=rembg_model,
            add_contact_shadow=add_contact_shadow,
            slot_image_map=slot_image_map or None,
        )
        messages.success(
            request,
            f"Capa Fundo Branco 1200x1200 e 4 Cards Informativos ({len(assets)} ativos, tema '{card_theme}') gerados com sucesso!",
        )
    except Exception as exc:
        messages.error(
            request,
            f"Falha ao gerar Capa e Cards no Estúdio de Mídia: {exc}",
        )

    return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)


@dashboard_staff_required
@require_POST
def proposal_generate_videos(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Recebe voz, ritmo, estilo de movimento e trilha BGM opcional e gera os vídeos 9:16 e 1:1."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related(
            "listing",
            "baseline_snapshot",
        ),
        pk=proposal_id,
    )

    _apply_edits_from_post(request, proposal)
    proposal.save(
        update_fields=[
            "proposed_title",
            "proposed_description",
            "proposed_attributes_json",
            "card_highlights_json",
            "video_script_json",
            "updated_at",
        ]
    )

    voice = (
        request.POST.get("voice")
        or request.POST.get("tts_voice")
        or "pt-BR-FranciscaNeural"
    ).strip()
    rate = (
        request.POST.get("rate")
        or request.POST.get("tts_rate")
        or "+8%"
    ).strip()
    motion_style = (request.POST.get("motion_style") or "ken_burns").strip()

    raw_vol = (request.POST.get("bgm_volume") or "0.12").strip()
    try:
        bgm_volume = max(0.05, min(0.30, float(raw_vol)))
    except ValueError:
        bgm_volume = 0.12

    bgm_path: str | None = None
    uploaded_bgm = request.FILES.get("bgm_file") or request.FILES.get("bgm")
    bgm_track_id_raw = request.POST.get("bgm_track_id", "").strip()

    if uploaded_bgm:
        track_name = (
            request.POST.get("bgm_track_name", "").strip()
            or Path(str(getattr(uploaded_bgm, "name", "Trilha BGM"))).stem
            or "Trilha BGM"
        )[:100]
        saved_track = AudioTrack.objects.create(
            name=track_name,
            audio_file=uploaded_bgm,
        )
        bgm_path = str(Path(saved_track.audio_file.path))
        proposal.media_assets_json = {
            **(proposal.media_assets_json or {}),
            "uploaded_bgm_path": bgm_path,
            "uploaded_bgm_url": saved_track.audio_file.url,
            "bgm_track_id": saved_track.pk,
        }
        proposal.save(update_fields=["media_assets_json", "updated_at"])
    elif bgm_track_id_raw.isdigit():
        selected_track = AudioTrack.objects.filter(pk=int(bgm_track_id_raw)).first()
        if selected_track and selected_track.audio_file:
            candidate_track_path = str(Path(selected_track.audio_file.path))
            if Path(candidate_track_path).exists():
                bgm_path = candidate_track_path
    elif isinstance(proposal.media_assets_json, dict) and proposal.media_assets_json.get(
        "uploaded_bgm_path"
    ):
        candidate_bgm = str(proposal.media_assets_json["uploaded_bgm_path"])
        if Path(candidate_bgm).exists():
            bgm_path = candidate_bgm

    try:
        videos = generate_videos_for_proposal(
            proposal=proposal,
            voice=voice,
            rate=rate,
            motion_style=motion_style,
            bgm_path=bgm_path,
            bgm_volume=bgm_volume,
        )
        messages.success(
            request,
            f"{len(videos)} vídeo(s) (9:16 e 1:1) gerados com sucesso ({motion_style}, voz {voice} {rate})!",
        )
    except Exception as exc:
        messages.error(
            request,
            f"Não foi possível gerar os vídeos: {exc}",
        )

    return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)


@dashboard_staff_required
@require_http_methods(["GET", "POST"])
def proposal_detail(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Tela 2: Revisão Lado a Lado Antes vs Depois, Estúdio de Mídia Interativo, Dry-Run e Rollback."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related(
            "listing",
            "listing__account",
            "baseline_snapshot",
        ),
        pk=proposal_id,
    )
    listing = proposal.listing
    baseline = proposal.baseline_snapshot
    write_enabled = bool(getattr(settings, "MARKETPLACE_WRITE_ENABLED", False))

    dry_run_result: dict[str, Any] | None = None
    dry_run_json_pretty: str = ""

    if request.method == "POST":
        action = request.POST.get("action", "").strip()

        if action == "save_draft":
            _apply_edits_from_post(request, proposal)
            proposal.save(
                update_fields=[
                    "proposed_title",
                    "proposed_description",
                    "proposed_attributes_json",
                    "card_highlights_json",
                    "video_script_json",
                    "updated_at",
                ]
            )
            record_audit_event(
                listing=listing,
                proposal=proposal,
                actor=request.user,
                event_type=AuditEventTypeChoices.EDITED,
                summary=f"Rascunho da Proposta #{proposal.pk} editado e salvo manualmente.",
                metadata={"title_length": len(proposal.proposed_title or "")},
            )
            messages.info(
                request,
                f"Rascunho da Proposta #{proposal.pk} salvo com sucesso (status mantido: {proposal.get_status_display()}).",
            )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

        elif action == "save_approve":
            _apply_edits_from_post(request, proposal)
            proposal.status = ProposalStatus.APPROVED
            proposal.save(
                update_fields=[
                    "proposed_title",
                    "proposed_description",
                    "proposed_attributes_json",
                    "card_highlights_json",
                    "video_script_json",
                    "status",
                    "updated_at",
                ]
            )
            record_audit_event(
                listing=listing,
                proposal=proposal,
                actor=request.user,
                event_type=AuditEventTypeChoices.APPROVED,
                summary=f"Proposta #{proposal.pk} revisada e marcada como APROVADA.",
                metadata={"confidence_score": proposal.confidence_score},
            )
            messages.success(
                request,
                f"Proposta #{proposal.pk} salva e marcada como APROVADA.",
            )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

        elif action == "reject":
            proposal.status = ProposalStatus.REJECTED
            proposal.save(update_fields=["status", "updated_at"])
            record_audit_event(
                listing=listing,
                proposal=proposal,
                actor=request.user,
                event_type=AuditEventTypeChoices.REJECTED,
                severity=AuditSeverityChoices.WARNING,
                summary=f"Proposta #{proposal.pk} marcada como REJEITADA na revisão.",
            )
            messages.warning(
                request,
                f"Proposta #{proposal.pk} marcada como REJEITADA.",
            )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

        elif action == "generate_images":
            return proposal_generate_images(request, proposal_id=proposal.pk)

        elif action == "generate_videos":
            return proposal_generate_videos(request, proposal_id=proposal.pk)

        elif action == "dry_run":
            _apply_edits_from_post(request, proposal)
            proposal.save(
                update_fields=[
                    "proposed_title",
                    "proposed_description",
                    "proposed_attributes_json",
                    "card_highlights_json",
                    "video_script_json",
                    "updated_at",
                ]
            )
            dry_run_result = simulate_proposal_patch(proposal)
            dry_run_json_pretty = json.dumps(
                dry_run_result,
                indent=2,
                ensure_ascii=False,
            )
            messages.info(
                request,
                "Simulação Dry-Run executada com sucesso (nenhum dado foi enviado ao marketplace).",
            )

        elif action == "publish":
            _apply_edits_from_post(request, proposal)
            proposal.save(
                update_fields=[
                    "proposed_title",
                    "proposed_description",
                    "proposed_attributes_json",
                    "card_highlights_json",
                    "video_script_json",
                    "updated_at",
                ]
            )
            try:
                pub_result = publish_proposal(proposal)
                dry_run_result = pub_result
                dry_run_json_pretty = json.dumps(
                    pub_result,
                    indent=2,
                    ensure_ascii=False,
                )
                messages.success(
                    request,
                    f"Anúncio {listing.external_id} atualizado com sucesso no marketplace!",
                )
            except (
                WriteDisabledError,
                CircuitBreakerOpenError,
                DailyPatchQuotaExceededError,
                MarketplaceAPIError,
            ) as exc:
                messages.error(request, f"Não foi possível publicar: {exc}")

        elif action == "rollback":
            is_dry_rollback = not write_enabled
            try:
                rb_result = rollback_listing_to_baseline(
                    listing=listing,
                    dry_run=is_dry_rollback,
                )
                dry_run_result = rb_result
                dry_run_json_pretty = json.dumps(
                    rb_result,
                    indent=2,
                    ensure_ascii=False,
                )
                if is_dry_rollback:
                    messages.warning(
                        request,
                        "Modo Somente Leitura ativo: exibindo preview Dry-Run do payload de Rollback.",
                    )
                else:
                    messages.success(
                        request,
                        f"Rollback do anúncio {listing.external_id} para o Snapshot Baseline concluído!",
                    )
            except (
                WriteDisabledError,
                CircuitBreakerOpenError,
                MarketplaceAPIError,
                ValueError,
            ) as exc:
                messages.error(request, f"Falha no Rollback: {exc}")

    raw_item = baseline.raw_item_json or {}
    raw_desc = baseline.raw_description_json or {}

    original_pictures: list[str] = []
    if raw_item.get("local_source_image_url"):
        original_pictures.append(str(raw_item["local_source_image_url"]))
    for pic in raw_item.get("pictures") or []:
        if isinstance(pic, dict):
            url = pic.get("secure_url") or pic.get("url")
            if url and str(url) not in original_pictures:
                original_pictures.append(str(url))

    original_attributes = [
        {
            "id": a.get("id", ""),
            "name": a.get("name", a.get("id", "")),
            "value_name": a.get("value_name", ""),
        }
        for a in (raw_item.get("attributes") or [])
        if isinstance(a, dict)
    ]

    ready_assets = list(
        proposal.media_assets.filter(status=MediaAssetStatus.READY).order_by("id")
    )
    image_types = {
        MediaAssetType.WHITE_BG_COVER,
        MediaAssetType.INFO_CARD_BENEFITS,
        MediaAssetType.INFO_CARD_SPECS,
        MediaAssetType.INFO_CARD_PACKAGE,
        MediaAssetType.INFO_CARD_COMPATIBILITY,
        MediaAssetType.CUTOUT_PNG,
    }
    video_types = {
        MediaAssetType.VIDEO_VERTICAL_9_16,
        MediaAssetType.VIDEO_SQUARE_1_1,
    }
    studio_image_assets = [
        a for a in ready_assets if a.asset_type in image_types and a.file
    ]
    studio_video_assets = [
        a for a in ready_assets if a.asset_type in video_types and a.file
    ]

    raw_highlights = (
        list(proposal.card_highlights_json)
        if isinstance(proposal.card_highlights_json, list)
        else []
    )
    highlight_slots = [
        raw_highlights[i] if i < len(raw_highlights) else ""
        for i in range(4)
    ]

    video_script = (
        proposal.video_script_json
        if isinstance(proposal.video_script_json, dict)
        else {}
    )
    video_scenes_list = (
        video_script.get("scenes")
        if isinstance(video_script.get("scenes"), list)
        else []
    )
    video_scenes_text = "\n".join(str(s) for s in video_scenes_list if s)

    listing_proposals = list(listing.proposals.order_by("created_at", "id"))
    total_versions = len(listing_proposals)
    proposal_versions: list[dict[str, Any]] = [
        {
            "version_number": idx,
            "proposal": prop_item,
            "is_current": prop_item.pk == proposal.pk,
            "is_latest": idx == total_versions,
        }
        for idx, prop_item in enumerate(listing_proposals, start=1)
    ]
    seo_checklist = evaluate_proposal_seo_metrics(
        proposal=proposal,
        baseline_snapshot=baseline,
    )

    facts_dict = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    saved_autosuggest_terms = (
        facts_dict.get("_ml_autosuggest_terms")
        if isinstance(facts_dict.get("_ml_autosuggest_terms"), list)
        else []
    )
    autosuggest_seed_query = extract_seed_query(
        proposal.proposed_title or listing.original_title
    )

    # Galeria ordenada para o Simulador de Vitrine Comprador (Capa Branca -> 4 Cards -> Fallback original)
    storefront_order = [
        MediaAssetType.WHITE_BG_COVER,
        MediaAssetType.INFO_CARD_BENEFITS,
        MediaAssetType.INFO_CARD_SPECS,
        MediaAssetType.INFO_CARD_PACKAGE,
        MediaAssetType.INFO_CARD_COMPATIBILITY,
    ]
    latest_img_by_type: dict[str, str] = {}
    for img_asset in studio_image_assets:
        if img_asset.asset_type in storefront_order and img_asset.file:
            latest_img_by_type[img_asset.asset_type] = img_asset.file.url

    storefront_gallery: list[dict[str, str]] = []
    label_map = dict(MediaAssetType.choices)
    for asset_code in storefront_order:
        if asset_code in latest_img_by_type:
            storefront_gallery.append(
                {
                    "url": latest_img_by_type[asset_code],
                    "label": str(label_map.get(asset_code, asset_code)),
                }
            )
    if not storefront_gallery:
        for idx, pic_url in enumerate(original_pictures, start=1):
            storefront_gallery.append(
                {
                    "url": pic_url,
                    "label": f"Foto Original #{idx}",
                }
            )

    # Item 31 — Tarefa 3: Diff Visual Palavra por Palavra (Original vs Atual ou Versão Anterior vs Atual)
    original_title_text = str(raw_item.get("title") or listing.original_title or "")
    original_desc_text = str(raw_desc.get("plain_text") or "")

    compare_with_raw = request.GET.get("compare_with", "").strip()
    compared_proposal: OptimizationProposal | None = None
    if compare_with_raw.isdigit() and int(compare_with_raw) != proposal.pk:
        compared_proposal = listing.proposals.filter(pk=int(compare_with_raw)).first()

    if compared_proposal is not None:
        compare_base_title = compared_proposal.proposed_title
        compare_base_description = compared_proposal.proposed_description
        compare_source_label = (
            f"Proposta #{compared_proposal.pk} (Score {compared_proposal.confidence_score}/100)"
        )
        active_compare_with = str(compared_proposal.pk)
    else:
        compare_base_title = original_title_text
        compare_base_description = original_desc_text
        compare_source_label = f"Snapshot Original Imutável (#{baseline.pk})"
        active_compare_with = "baseline"

    title_diff = build_word_diff(compare_base_title, proposal.proposed_title)
    description_diff = build_word_diff(
        compare_base_description,
        proposal.proposed_description,
    )

    # Item 31 — Tarefa 4: Navegação Sequencial na Fila (prev_proposal_id e next_pending_proposal_id)
    prev_proposal_id = (
        OptimizationProposal.objects.filter(pk__lt=proposal.pk)
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
    )
    next_pending_proposal_id = (
        OptimizationProposal.objects.filter(
            status=ProposalStatus.PENDING_REVIEW,
            pk__gt=proposal.pk,
        )
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
        or OptimizationProposal.objects.filter(
            status=ProposalStatus.PENDING_REVIEW,
        )
        .exclude(pk=proposal.pk)
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
        or OptimizationProposal.objects.filter(pk__gt=proposal.pk)
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
    )

    context = {
        **_base_dashboard_context(active_nav="queue"),
        "proposal": proposal,
        "listing": listing,
        "baseline": baseline,
        "original_title": original_title_text,
        "original_description": original_desc_text,
        "original_attributes": original_attributes,
        "original_pictures": original_pictures,
        "proposed_attributes": proposal.proposed_attributes_json or [],
        "card_highlights": raw_highlights,
        "highlight_slots": highlight_slots,
        "video_script": video_script,
        "video_scenes_text": video_scenes_text,
        "extracted_facts": facts_dict,
        "studio_image_assets": studio_image_assets,
        "studio_video_assets": studio_video_assets,
        "dry_run_result": dry_run_result,
        "dry_run_json_pretty": dry_run_json_pretty,
        "proposal_versions": proposal_versions,
        "seo_checklist": seo_checklist,
        "autosuggest_seed_query": autosuggest_seed_query,
        "saved_autosuggest_terms": saved_autosuggest_terms,
        "storefront_gallery": storefront_gallery,
        "title_diff": title_diff,
        "description_diff": description_diff,
        "compare_source_label": compare_source_label,
        "active_compare_with": active_compare_with,
        "prev_proposal_id": prev_proposal_id,
        "next_pending_proposal_id": next_pending_proposal_id,
        "source_images": list(listing.source_images.all()),
        "audio_tracks": list(AudioTrack.objects.all()),
        "studio_presets": list(
            StudioPreset.objects.select_related("bgm_track").all()
        ),
        "card_palette_choices": CardPaletteChoices.choices,
        "audit_events": list(
            listing.audit_events.select_related("actor", "proposal").order_by(
                "-created_at", "-id"
            )[:50]
        ),
        "wedrop_checks": list(
            listing.wedrop_checks.select_related("proposal").order_by(
                "-checked_at", "-id"
            )[:20]
        ),
        "latest_wedrop_check": listing.wedrop_checks.order_by(
            "-checked_at", "-id"
        ).first(),
    }
    return render(request, "dashboard/proposal_detail.html", context)


@dashboard_staff_required
@require_POST
def proposal_wedrop_check(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Executa verificação manual imediata do Guardião WeDrop Pós-Patch e registra na Timeline."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related(
            "listing",
            "listing__account",
            "baseline_snapshot",
        ),
        pk=proposal_id,
    )
    check = verify_wedrop_integrity(
        listing=proposal.listing,
        proposal=proposal,
        checkpoint=WeDropCheckpointChoices.MANUAL,
        actor=request.user,
    )
    if check.status == WeDropCheckStatusChoices.DRIFT_DETECTED:
        messages.error(request, f"Alerta Crítico do Guardião WeDrop: {check.notes}")
    elif check.status == WeDropCheckStatusChoices.ERROR:
        messages.warning(request, f"Guardião WeDrop: {check.notes}")
    else:
        messages.success(request, f"Guardião WeDrop: {check.notes}")

    return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)


@dashboard_staff_required
@require_GET
def proposal_export_zip(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Exporta em 1 clique o Kit Completo (.ZIP) em memória com copy, ficha técnica, capa, cards e vídeos."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related(
            "listing",
            "listing__account",
            "baseline_snapshot",
        ),
        pk=proposal_id,
    )
    zip_bytes, zip_filename = build_proposal_kit_zip(proposal)
    response = HttpResponse(zip_bytes, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{zip_filename}"'
    return response


@dashboard_staff_required
@require_GET
def proposal_ml_keywords(request: HttpRequest, proposal_id: int) -> JsonResponse:
    """Consulta sob demanda o Autosuggest público do Mercado Livre e retorna sugestões JSON."""
    proposal = get_object_or_404(
        OptimizationProposal.objects.select_related("listing"),
        pk=proposal_id,
    )
    raw_query = request.GET.get("q", "").strip()
    if not raw_query:
        raw_query = extract_seed_query(
            proposal.proposed_title or proposal.listing.original_title
        )
    suggestions = fetch_ml_autosuggest(raw_query, limit=8)
    return JsonResponse(
        {
            "proposal_id": proposal.pk,
            "query": raw_query,
            "suggestions": suggestions,
        }
    )


# ==============================================================================
# TAREFA 1 (ITEM 25): CONTAS & CONEXÕES ZERO-ADMIN (/dashboard/accounts/)
# ==============================================================================
@dashboard_staff_required
@require_GET
def accounts_list(request: HttpRequest) -> HttpResponse:
    """Lista todas as MarketplaceAccounts sem expor tokens descriptografados ou brutos."""
    quota_today = DailyQuotaLog.get_today()
    accounts_qs = MarketplaceAccount.objects.all().order_by("name")

    account_rows: list[dict[str, Any]] = []
    for acc in accounts_qs:
        has_token = bool(acc.encrypted_access_token)
        is_expiring = acc.is_token_expiring_soon() if has_token else True
        account_rows.append(
            {
                "id": acc.pk,
                "name": acc.name,
                "channel": acc.channel,
                "channel_display": acc.get_channel_display(),
                "seller_id": acc.seller_id,
                "has_oauth_token": has_token,
                "token_is_valid": has_token and not is_expiring,
                "token_expires_at": acc.token_expires_at,
                "patches_today": quota_today.get_account_patches_count(acc),
                "max_daily_patches": acc.max_daily_patches,
                "consecutive_errors": acc.consecutive_errors,
                "is_paused_by_circuit_breaker": acc.is_paused_by_circuit_breaker,
                "last_error_message": acc.last_error_message,
                "brand_logo_url": acc.brand_logo.url if acc.brand_logo else "",
                "card_palette": acc.card_palette,
                "card_palette_display": acc.get_card_palette_display(),
                "brand_tagline": acc.brand_tagline,
                "publish_window_enabled": acc.publish_window_enabled,
                "publish_window_start_hour": acc.publish_window_start_hour,
                "publish_window_end_hour": acc.publish_window_end_hour,
                "is_within_publish_window": acc.is_within_publish_window(),
                "next_publish_window_start": acc.next_publish_window_start(),
                "is_active": acc.is_active,
            }
        )

    context = {
        **_base_dashboard_context(active_nav="accounts"),
        "account_rows": account_rows,
        "channel_choices": ChannelChoices.choices,
        "card_palette_choices": CardPaletteChoices.choices,
    }
    return render(request, "dashboard/accounts.html", context)


@dashboard_staff_required
@require_POST
def account_create(request: HttpRequest) -> HttpResponse:
    """Cria uma nova MarketplaceAccount direto pelo painel web."""
    name = request.POST.get("name", "").strip()
    channel = request.POST.get("channel", ChannelChoices.MERCADO_LIVRE).strip()
    raw_max = request.POST.get("max_daily_patches", "30").strip()
    max_daily_patches = int(raw_max) if raw_max.isdigit() and int(raw_max) > 0 else 30

    if not name:
        messages.error(request, "O nome da loja é obrigatório.")
        return redirect("dashboard:accounts_list")

    valid_channels = {c for c, _ in ChannelChoices.choices}
    if channel not in valid_channels:
        channel = ChannelChoices.MERCADO_LIVRE

    acc = MarketplaceAccount.objects.create(
        name=name[:120],
        channel=channel,
        max_daily_patches=max_daily_patches,
        is_active=True,
    )
    messages.success(
        request,
        f"Conta '{acc.name}' ({acc.get_channel_display()}) criada com teto de {acc.max_daily_patches} patches/dia.",
    )
    return redirect("dashboard:accounts_list")


@dashboard_staff_required
@require_POST
def account_update(request: HttpRequest, account_id: int) -> HttpResponse:
    """Atualiza nome, max_daily_patches, is_active e identidade visual (brand_logo, card_palette, brand_tagline)."""
    acc = get_object_or_404(MarketplaceAccount, pk=account_id)
    name = request.POST.get("name", "").strip()
    raw_max = request.POST.get("max_daily_patches", "").strip()
    is_active = request.POST.get("is_active") in ("on", "true", "1")
    card_palette = request.POST.get("card_palette", "").strip()
    brand_tagline = request.POST.get("brand_tagline", "").strip()

    if name:
        acc.name = name[:120]
    if raw_max.isdigit() and int(raw_max) > 0:
        acc.max_daily_patches = int(raw_max)

    valid_palettes = {code for code, _ in CardPaletteChoices.choices}
    if card_palette in valid_palettes:
        acc.card_palette = card_palette
    if "brand_tagline" in request.POST:
        acc.brand_tagline = brand_tagline[:80]

    uploaded_logo = request.FILES.get("brand_logo")
    if uploaded_logo:
        acc.brand_logo = uploaded_logo
    elif request.POST.get("clear_brand_logo") in ("on", "true", "1"):
        acc.brand_logo = None

    if (
        "publish_window_enabled" in request.POST
        or "publish_window_start_hour" in request.POST
        or "publish_window_end_hour" in request.POST
        or "publish_window_form_present" in request.POST
    ):
        acc.publish_window_enabled = request.POST.get("publish_window_enabled") in (
            "on",
            "true",
            "1",
        )
        raw_start_h = request.POST.get("publish_window_start_hour", "").strip()
        raw_end_h = request.POST.get("publish_window_end_hour", "").strip()
        if raw_start_h.isdigit():
            acc.publish_window_start_hour = max(0, min(23, int(raw_start_h)))
        if raw_end_h.isdigit():
            acc.publish_window_end_hour = max(0, min(23, int(raw_end_h)))

    acc.is_active = is_active
    acc.save()

    messages.success(
        request,
        f"Configurações e identidade visual da conta '{acc.name}' atualizadas com sucesso.",
    )
    return redirect("dashboard:accounts_list")


@dashboard_staff_required
@require_POST
def account_reset_breaker(request: HttpRequest, account_id: int) -> HttpResponse:
    """Reseta o circuit-breaker, zera consecutive_errors e limpa o último erro da conta."""
    acc = get_object_or_404(MarketplaceAccount, pk=account_id)
    acc.reset_circuit_breaker()
    messages.success(
        request,
        f"Circuit-Breaker da conta '{acc.name}' resetado com sucesso (0 erros consecutivos).",
    )
    return redirect("dashboard:accounts_list")


@dashboard_staff_required
@require_POST
def account_run_watcher(request: HttpRequest, account_id: int) -> HttpResponse:
    """Dispara o Watcher manualmente para uma loja direto pelo navegador."""
    acc = get_object_or_404(MarketplaceAccount, pk=account_id)
    if not acc.seller_id:
        messages.warning(
            request,
            f"A conta '{acc.name}' ainda não possui Seller ID / OAuth conectado. Conecte o OAuth antes de rodar o Watcher.",
        )
        return redirect("dashboard:accounts_list")

    summary = sync_account_listings(account=acc, limit=10)
    if summary.get("errors"):
        err_text = "; ".join(str(e) for e in summary["errors"])
        messages.warning(
            request,
            f"Watcher executado para '{acc.name}' com avisos: {summary['detected']} novo(s), "
            f"{summary['updated_existing']} atualizado(s). Erros: {err_text}",
        )
    else:
        messages.success(
            request,
            f"Watcher concluído para '{acc.name}': {summary['detected']} anúncio(s) novo(s) capturado(s) e "
            f"{summary['updated_existing']} existente(s) sincronizado(s).",
        )
    return redirect("dashboard:accounts_list")


# ==============================================================================
# TAREFA 2 (ITEM 25): PROMPTS & BLOCKLIST ZERO-ADMIN (/dashboard/prompts/)
# ==============================================================================
@dashboard_staff_required
@require_GET
def prompts_list(request: HttpRequest) -> HttpResponse:
    """Lista e filtra todos os PromptConfigs por sub-agente e canal."""
    prompts_qs = PromptConfig.objects.all().order_by("agent_name", "channel", "-version")

    selected_agent = request.GET.get("agent_name", "").strip()
    selected_channel = request.GET.get("channel", "").strip()

    if selected_agent:
        prompts_qs = prompts_qs.filter(agent_name=selected_agent)
    if selected_channel:
        prompts_qs = prompts_qs.filter(channel=selected_channel)

    context = {
        **_base_dashboard_context(active_nav="prompts"),
        "prompts": prompts_qs,
        "agent_choices": AgentNameChoices.choices,
        "channel_choices": PromptChannelChoices.choices,
        "selected_agent": selected_agent,
        "selected_channel": selected_channel,
    }
    return render(request, "dashboard/prompts.html", context)


@dashboard_staff_required
@require_POST
def prompts_seed_defaults(request: HttpRequest) -> HttpResponse:
    """Garante de forma idempotente os 4 prompts padrão sem sobrescrever customizações existentes."""
    created_count = 0
    for item in DEFAULT_PROMPTS:
        exists = PromptConfig.objects.filter(
            agent_name=item["agent_name"],
            channel=item["channel"],
        ).exists()
        if not exists:
            PromptConfig.objects.create(
                agent_name=item["agent_name"],
                channel=item["channel"],
                version=item["version"],
                system_prompt=item["system_prompt"],
                forbidden_terms=item["forbidden_terms"],
                is_active=True,
            )
            created_count += 1

    messages.success(
        request,
        f"Verificação de prompts padrão concluída: {created_count} configuração(ões) padrão adicionada(s).",
    )
    return redirect("dashboard:prompts_list")


@dashboard_staff_required
@require_POST
def prompts_upgrade_v2(request: HttpRequest) -> HttpResponse:
    """Promove de forma idempotente os 4 sub-agentes para os prompts calibrados v2 preservando a v1 no histórico."""
    summary = upgrade_prompts_to_v2()
    messages.success(
        request,
        f"Prompts Calibrados (v2) aplicados com sucesso: {summary['created_v2']} criado(s), "
        f"{summary['activated_v2']} v2 ativo(s) e {summary['deactivated_older']} versão(ões) anterior(es) preservada(s) no histórico.",
    )
    return redirect("dashboard:prompts_list")


@dashboard_staff_required
@require_http_methods(["GET", "POST"])
def prompt_create_or_edit(
    request: HttpRequest,
    prompt_id: int | None = None,
) -> HttpResponse:
    """Cria ou edita um PromptConfig convertendo forbidden_terms de 1 termo por linha para JSON."""
    prompt_obj = (
        get_object_or_404(PromptConfig, pk=prompt_id)
        if prompt_id is not None
        else None
    )

    if request.method == "POST":
        agent_name = request.POST.get(
            "agent_name",
            prompt_obj.agent_name if prompt_obj else AgentNameChoices.SEO_COPY,
        ).strip()
        channel = request.POST.get(
            "channel",
            prompt_obj.channel if prompt_obj else PromptChannelChoices.ALL,
        ).strip()
        raw_version = request.POST.get(
            "version",
            str(prompt_obj.version if prompt_obj else 1),
        ).strip()
        version = int(raw_version) if raw_version.isdigit() and int(raw_version) > 0 else 1
        system_prompt = request.POST.get("system_prompt", "").strip()
        raw_forbidden = request.POST.get("forbidden_terms_text", "")
        forbidden_list = _parse_forbidden_terms_lines(raw_forbidden)
        is_active = request.POST.get("is_active") in ("on", "true", "1")

        if not system_prompt:
            messages.error(request, "O campo System Prompt não pode ficar vazio.")
        else:
            if prompt_obj is None:
                prompt_obj = PromptConfig.objects.create(
                    agent_name=agent_name,
                    channel=channel,
                    version=version,
                    system_prompt=system_prompt,
                    forbidden_terms=forbidden_list,
                    is_active=is_active,
                )
                messages.success(
                    request,
                    f"Prompt {prompt_obj.agent_name} [{prompt_obj.channel}] v{prompt_obj.version} criado com sucesso!",
                )
            else:
                prompt_obj.agent_name = agent_name
                prompt_obj.channel = channel
                prompt_obj.version = version
                prompt_obj.system_prompt = system_prompt
                prompt_obj.forbidden_terms = forbidden_list
                prompt_obj.is_active = is_active
                prompt_obj.save()
                messages.success(
                    request,
                    f"Prompt {prompt_obj.agent_name} [{prompt_obj.channel}] v{prompt_obj.version} atualizado com sucesso!",
                )
            return redirect("dashboard:prompts_list")

    forbidden_terms_text = ""
    if prompt_obj and isinstance(prompt_obj.forbidden_terms, list):
        forbidden_terms_text = "\n".join(
            str(t) for t in prompt_obj.forbidden_terms if str(t).strip()
        )

    context = {
        **_base_dashboard_context(active_nav="prompts"),
        "prompt_obj": prompt_obj,
        "agent_choices": AgentNameChoices.choices,
        "channel_choices": PromptChannelChoices.choices,
        "forbidden_terms_text": forbidden_terms_text,
    }
    return render(request, "dashboard/prompt_edit.html", context)


@dashboard_staff_required
@require_POST
def prompt_clone_version(request: HttpRequest, prompt_id: int) -> HttpResponse:
    """Duplica um PromptConfig incrementando version + 1 e mantendo a versão anterior como histórico."""
    source = get_object_or_404(PromptConfig, pk=prompt_id)
    max_ver = (
        PromptConfig.objects.filter(
            agent_name=source.agent_name,
            channel=source.channel,
        ).aggregate(Max("version"))["version__max"]
        or source.version
    )
    new_version = int(max_ver) + 1

    cloned = PromptConfig.objects.create(
        agent_name=source.agent_name,
        channel=source.channel,
        version=new_version,
        system_prompt=source.system_prompt,
        forbidden_terms=list(source.forbidden_terms)
        if isinstance(source.forbidden_terms, list)
        else [],
        is_active=True,
    )
    messages.success(
        request,
        f"Nova versão v{cloned.version} criada a partir da v{source.version}.",
    )
    return redirect("dashboard:prompt_edit", prompt_id=cloned.pk)


@dashboard_staff_required
@require_POST
def prompt_toggle_active(request: HttpRequest, prompt_id: int) -> HttpResponse:
    """Alterna o status is_active de um PromptConfig."""
    prompt_obj = get_object_or_404(PromptConfig, pk=prompt_id)
    prompt_obj.is_active = not prompt_obj.is_active
    prompt_obj.save(update_fields=["is_active", "updated_at"])
    state_str = "ATIVADO" if prompt_obj.is_active else "DESATIVADO"
    messages.info(
        request,
        f"Prompt {prompt_obj.agent_name} [{prompt_obj.channel}] v{prompt_obj.version} {state_str}.",
    )
    return redirect("dashboard:prompts_list")


# ==============================================================================
# TAREFA 3 (ITEM 25): COTAS & SAÚDE DO SISTEMA ZERO-ADMIN (/dashboard/quotas/)
# ==============================================================================
@dashboard_staff_required
@require_GET
def quotas_dashboard(request: HttpRequest) -> HttpResponse:
    """Exibe consumo diário de tokens LLM, histórico de 14 dias, flags seguras e falhas recentes."""
    today_log = DailyQuotaLog.get_today()
    daily_limit = max(1, int(getattr(settings, "DAILY_LLM_TOKEN_LIMIT", 500000)))
    tokens_today = today_log.total_llm_tokens
    usage_percent = min(100, int(round((tokens_today / float(daily_limit)) * 100)))
    is_budget_critical = usage_percent > 80

    accounts_by_id = {
        str(acc.pk): acc.name for acc in MarketplaceAccount.objects.all()
    }
    patches_map = (
        today_log.patches_sent_by_account
        if isinstance(today_log.patches_sent_by_account, dict)
        else {}
    )
    patches_by_account_list: list[dict[str, Any]] = []
    total_patches_today = 0
    for acc_id_str, count_val in patches_map.items():
        c = int(count_val or 0)
        total_patches_today += c
        patches_by_account_list.append(
            {
                "account_id": acc_id_str,
                "account_name": accounts_by_id.get(acc_id_str, f"Conta #{acc_id_str}"),
                "count": c,
            }
        )

    history_rows: list[dict[str, Any]] = []
    for log_item in DailyQuotaLog.objects.all().order_by("-date")[:14]:
        item_patches_map = (
            log_item.patches_sent_by_account
            if isinstance(log_item.patches_sent_by_account, dict)
            else {}
        )
        item_patches_total = sum(int(v or 0) for v in item_patches_map.values())
        history_rows.append(
            {
                "log": log_item,
                "total_tokens": log_item.total_llm_tokens,
                "total_patches": item_patches_total,
            }
        )

    safe_env_config = [
        {
            "key": "MARKETPLACE_WRITE_ENABLED",
            "value": str(bool(getattr(settings, "MARKETPLACE_WRITE_ENABLED", False))),
            "is_warning": not bool(getattr(settings, "MARKETPLACE_WRITE_ENABLED", False)),
        },
        {
            "key": "GEMINI_MODEL",
            "value": str(getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")),
            "is_warning": False,
        },
        {
            "key": "DAILY_LLM_TOKEN_LIMIT",
            "value": f"{daily_limit} tokens/dia",
            "is_warning": False,
        },
        {
            "key": "REMBG_MODEL_NAME",
            "value": str(getattr(settings, "REMBG_MODEL_NAME", "u2netp")),
            "is_warning": False,
        },
        {
            "key": "TTS_VOICE",
            "value": str(getattr(settings, "TTS_VOICE", "pt-BR-FranciscaNeural")),
            "is_warning": False,
        },
        {
            "key": "PUBLISH_JITTER_RANGE",
            "value": (
                f"{getattr(settings, 'PUBLISH_JITTER_MIN_SECONDS', 45)}s – "
                f"{getattr(settings, 'PUBLISH_JITTER_MAX_SECONDS', 150)}s"
            ),
            "is_warning": False,
        },
    ]

    failed_proposals = list(
        OptimizationProposal.objects.select_related("listing")
        .filter(Q(status=ProposalStatus.FAILED) | ~Q(error_message=""))
        .order_by("-updated_at")[:10]
    )
    failed_listings = list(
        Listing.objects.select_related("account")
        .filter(status=ListingStatus.FAILED)
        .order_by("-updated_at")[:10]
    )
    recent_wedrop_checks = list(
        WeDropIntegrityCheck.objects.select_related(
            "listing",
            "listing__account",
            "proposal",
        ).order_by("-checked_at", "-id")[:10]
    )
    wedrop_drift_count = WeDropIntegrityCheck.objects.filter(
        status=WeDropCheckStatusChoices.DRIFT_DETECTED
    ).count()

    context = {
        **_base_dashboard_context(active_nav="quotas"),
        "today_log": today_log,
        "daily_limit": daily_limit,
        "tokens_today": tokens_today,
        "usage_percent": usage_percent,
        "is_budget_critical": is_budget_critical,
        "total_patches_today": total_patches_today,
        "patches_by_account_list": patches_by_account_list,
        "history_rows": history_rows,
        "safe_env_config": safe_env_config,
        "failed_proposals": failed_proposals,
        "failed_listings": failed_listings,
        "recent_wedrop_checks": recent_wedrop_checks,
        "wedrop_drift_count": wedrop_drift_count,
    }
    return render(request, "dashboard/quotas.html", context)
