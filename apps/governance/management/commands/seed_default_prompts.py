"""Comando idempotente para popular os prompts padrão (v1) ou aplicar upgrade calibrado (v2)."""
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.governance.defaults import DEFAULT_PROMPTS, upgrade_prompts_to_v2
from apps.governance.models import PromptConfig


class Command(BaseCommand):
    """Popula os PromptConfigs iniciais (v1) ou promove de forma idempotente para os prompts calibrados (v2)."""

    help = (
        "Popula de forma idempotente os 4 prompts padrão (EXTRACTOR, ATTRIBUTES, SEO_COPY, AUDITOR). "
        "Use --upgrade-v2 para ativar a versão 2 calibrada preservando a v1 no histórico."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--upgrade-v2",
            action="store_true",
            help="Cria e ativa a versão 2 (v2) calibrada para os 4 sub-agentes, desativando a v1 sem apagá-la.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options.get("upgrade_v2"):
            summary = upgrade_prompts_to_v2()
            self.stdout.write(
                self.style.SUCCESS(
                    f"Upgrade de prompts v2 concluído: {summary['created_v2']} criado(s), "
                    f"{summary['activated_v2']} v2 ativo(s), "
                    f"{summary['deactivated_older']} versão(ões) anterior(es) desativada(s) e preservada(s)."
                )
            )
            return

        created_count = 0
        updated_count = 0

        for item in DEFAULT_PROMPTS:
            _, created = PromptConfig.objects.update_or_create(
                agent_name=item["agent_name"],
                channel=item["channel"],
                version=item["version"],
                defaults={
                    "system_prompt": item["system_prompt"],
                    "forbidden_terms": item["forbidden_terms"],
                    "is_active": True,
                },
            )
            if created:
                created_count += 1
            else:
                updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Seed de prompts concluído: {created_count} criado(s), {updated_count} atualizado(s)."
            )
        )
