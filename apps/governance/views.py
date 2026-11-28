"""Views do Painel Operacional Zero-Terminal (Dark Mode): Login, Fila, Catálogo, Propostas e Estúdio de Mídia."""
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
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts_vault.models import ChannelChoices, MarketplaceAccount
from apps.agents.pipeline import OptimizationPipelineService
from apps.catalog.management.commands.seed_mock_wedrop_listings import (
    MOCK_CATEGORY_ATTRIBUTES,
)
from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
)
from apps.catalog.services.publisher import publish_proposal, simulate_proposal_patch
from apps.catalog.services.rollback import rollback_listing_to_baseline
from apps.governance.models import DailyQuotaLog
from apps.marketplaces.exceptions import (
    CircuitBreakerOpenError,
    DailyPatchQuotaExceededError,
    MarketplaceAPIError,
    WriteDisabledError,
)
from apps.marketplaces.sanitizer import FORBIDDEN_ATTRIBUTE_IDS
from apps.media_studio.models import MediaAssetStatus, MediaAssetType
from apps.media_studio.services.pipeline import (
    generate_images_for_proposal,
    generate_videos_for_proposal,
)


def dashboard_staff_required(view_func: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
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

    next_url = request.GET.get("next") or request.POST.get("next") or reverse("dashboard:queue")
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
        error_message = "Credenciais inválidas ou usuário sem permissão de operador (staff)."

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
                    thumb_url = str(pics[0].get("secure_url") or pics[0].get("url") or "")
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

        pictures_list = [{"url": local_img_url, "secure_url": local_img_url}] if local_img_url else []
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
def proposal_generate_images(request: HttpRequest, proposal_id: int) -> HttpResponse:
    """Recebe upload opcional de foto real, atualiza highlights/atributos e gera Capa 1200x1200 + 2 Cards."""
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

    try:
        assets = generate_images_for_proposal(
            proposal=proposal,
            source_image_path=source_image_path,
            use_sample_image=True,
        )
        messages.success(
            request,
            f"Capa Fundo Branco 1200x1200 e Cards Informativos ({len(assets)} ativos) gerados com sucesso!",
        )
    except Exception as exc:
        messages.error(
            request,
            f"Falha ao gerar Capa e Cards no Estúdio de Mídia: {exc}",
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
            messages.success(
                request,
                f"Proposta #{proposal.pk} salva e marcada como APROVADA.",
            )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

        elif action == "reject":
            proposal.status = ProposalStatus.REJECTED
            proposal.save(update_fields=["status", "updated_at"])
            messages.warning(
                request,
                f"Proposta #{proposal.pk} marcada como REJEITADA.",
            )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

        elif action == "generate_images":
            return proposal_generate_images(request, proposal_id=proposal.pk)

        elif action == "generate_videos":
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
                videos = generate_videos_for_proposal(proposal=proposal)
                messages.success(
                    request,
                    f"{len(videos)} vídeo(s) (9:16 e 1:1) gerados com sucesso usando o roteiro atualizado!",
                )
            except Exception as exc:
                messages.error(
                    request,
                    f"Não foi possível gerar os vídeos: {exc}",
                )
            return redirect("dashboard:proposal_detail", proposal_id=proposal.pk)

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

    context = {
        **_base_dashboard_context(active_nav="queue"),
        "proposal": proposal,
        "listing": listing,
        "baseline": baseline,
        "original_title": raw_item.get("title") or listing.original_title,
        "original_description": raw_desc.get("plain_text", ""),
        "original_attributes": original_attributes,
        "original_pictures": original_pictures,
        "proposed_attributes": proposal.proposed_attributes_json or [],
        "card_highlights": raw_highlights,
        "highlight_slots": highlight_slots,
        "video_script": video_script,
        "video_scenes_text": video_scenes_text,
        "extracted_facts": proposal.extracted_facts_json or {},
        "studio_image_assets": studio_image_assets,
        "studio_video_assets": studio_video_assets,
        "dry_run_result": dry_run_result,
        "dry_run_json_pretty": dry_run_json_pretty,
    }
    return render(request, "dashboard/proposal_detail.html", context)


@dashboard_staff_required
@require_GET
def dashboard_accounts_stub(request: HttpRequest) -> HttpResponse:
    """Stub limpo para Contas & Conexões (Item 25)."""
    return render(
        request,
        "dashboard/stub_section.html",
        {
            **_base_dashboard_context(active_nav="accounts"),
            "section_title": "Contas & Conexões (OAuth, Cotas e Circuit-Breaker)",
            "section_subtitle": "Em breve — Item 25 (Painel de Gestão Zero-Admin)",
            "section_description": (
                "Esta seção permitirá gerenciar contas do Mercado Livre, Shopee e TikTok Shop, "
                "monitorar validade de tokens OAuth, resetar o circuit-breaker e disparar o Watcher "
                "manualmente sem precisar abrir o Django Admin."
            ),
        },
    )


@dashboard_staff_required
@require_GET
def dashboard_prompts_stub(request: HttpRequest) -> HttpResponse:
    """Stub limpo para Prompts & Blocklist (Item 25)."""
    return render(
        request,
        "dashboard/stub_section.html",
        {
            **_base_dashboard_context(active_nav="prompts"),
            "section_title": "Prompts dos 4 Sub-Agentes & Blocklist",
            "section_subtitle": "Em breve — Item 25 (Painel de Gestão Zero-Admin)",
            "section_description": (
                "Esta seção permitirá editar e versionar os prompts de sistema (EXTRACTOR, ATTRIBUTES, "
                "SEO_COPY, AUDITOR) e gerenciar a blocklist de termos proibidos diretamente no painel."
            ),
        },
    )


@dashboard_staff_required
@require_GET
def dashboard_quotas_stub(request: HttpRequest) -> HttpResponse:
    """Stub limpo para Cotas & Saúde do Sistema (Item 25)."""
    return render(
        request,
        "dashboard/stub_section.html",
        {
            **_base_dashboard_context(active_nav="quotas"),
            "section_title": "Cotas Diárias, Tokens LLM & Saúde do Sistema",
            "section_subtitle": "Em breve — Item 25 (Painel de Gestão Zero-Admin)",
            "section_description": (
                "Esta seção exibirá o histórico diário de consumo de tokens do Gemini 2.5 Flash, "
                "jobs do Estúdio de Mídia (queue_media) e patches enviados por loja."
            ),
        },
    )
