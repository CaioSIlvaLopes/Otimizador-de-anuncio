"""Model MarketplaceAccount com cofre Fernet de tokens OAuth, Circuit-Breaker, Identidade Visual e Janela Segura."""
from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from .crypto import decrypt_secret, encrypt_secret


class ChannelChoices(models.TextChoices):
    """Canais de marketplace suportados pelo motor."""

    MERCADO_LIVRE = "MERCADO_LIVRE", "Mercado Livre"
    SHOPEE = "SHOPEE", "Shopee"
    TIKTOK_SHOP = "TIKTOK_SHOP", "TikTok Shop"


class CardPaletteChoices(models.TextChoices):
    """Paletas visuais disponíveis para os 4 cards informativos 1200x1200 da loja."""

    LIGHT = "light", "Claro Clean"
    DARK = "dark", "Escuro Técnico"
    MP072_LIGHT = "mp072_light", "MP072 Palladian Claro"
    MP072_DARK = "mp072_dark", "MP072 Abyssal Escuro"


class MarketplaceAccount(models.Model):
    """Conta de loja conectada a um marketplace com tokens criptografados, circuit-breaker e identidade visual."""

    CIRCUIT_BREAKER_THRESHOLD = 3

    name = models.CharField(
        "Apelido da Loja",
        max_length=120,
        help_text="Ex: ML Principal",
    )
    channel = models.CharField(
        "Canal",
        max_length=30,
        choices=ChannelChoices.choices,
        default=ChannelChoices.MERCADO_LIVRE,
    )
    seller_id = models.CharField(
        "Seller ID Externo",
        max_length=100,
        blank=True,
        help_text="Preenchido automaticamente com o user_id do marketplace após OAuth.",
    )
    encrypted_access_token = models.TextField(
        "Access Token (Criptografado)",
        blank=True,
    )
    encrypted_refresh_token = models.TextField(
        "Refresh Token (Criptografado)",
        blank=True,
    )
    token_expires_at = models.DateTimeField(
        "Expiração do Token",
        null=True,
        blank=True,
    )
    max_daily_patches = models.PositiveIntegerField(
        "Cota Diária de Patches",
        default=50,
    )
    consecutive_errors = models.PositiveIntegerField(
        "Erros Consecutivos de API",
        default=0,
    )
    is_paused_by_circuit_breaker = models.BooleanField(
        "Pausado por Circuit-Breaker",
        default=False,
    )
    last_error_message = models.TextField(
        "Última Mensagem de Erro",
        blank=True,
        default="",
    )
    brand_logo = models.ImageField(
        "Logo da Loja (Cards Informativos)",
        upload_to="uploads/store_logos/",
        blank=True,
        null=True,
    )
    card_palette = models.CharField(
        "Paleta Padrão dos Cards (1200x1200)",
        max_length=24,
        choices=CardPaletteChoices.choices,
        default=CardPaletteChoices.MP072_LIGHT,
    )
    brand_tagline = models.CharField(
        "Tagline / Assinatura nos Cards",
        max_length=80,
        blank=True,
        default="",
        help_text="Exibida discretamente apenas nos 4 cards informativos (nunca na capa branca).",
    )
    publish_window_enabled = models.BooleanField(
        "Ativar Janela Segura de Publicação",
        default=False,
    )
    publish_window_start_hour = models.PositiveSmallIntegerField(
        "Hora Inicial da Janela Segura (0-23)",
        default=8,
    )
    publish_window_end_hour = models.PositiveSmallIntegerField(
        "Hora Final da Janela Segura (0-23)",
        default=21,
    )
    is_active = models.BooleanField(
        "Ativa",
        default=True,
    )
    created_at = models.DateTimeField(
        "Criado em",
        auto_now_add=True,
    )
    updated_at = models.DateTimeField(
        "Atualizado em",
        auto_now=True,
    )

    class Meta:
        verbose_name = "Conta de Marketplace"
        verbose_name_plural = "Contas de Marketplace"
        ordering = ["name"]

    def __str__(self) -> str:
        seller_suffix = f" ({self.seller_id})" if self.seller_id else ""
        return f"{self.name} [{self.get_channel_display()}]{seller_suffix}"

    def set_tokens(
        self,
        access_token: str,
        refresh_token: str,
        expires_in_seconds: int,
    ) -> None:
        """Criptografa os tokens OAuth, calcula token_expires_at e persiste se a conta já existir."""
        self.encrypted_access_token = encrypt_secret(access_token)
        if refresh_token:
            self.encrypted_refresh_token = encrypt_secret(refresh_token)
        self.token_expires_at = timezone.now() + timedelta(
            seconds=int(expires_in_seconds)
        )
        if self.pk is not None:
            self.save(
                update_fields=[
                    "encrypted_access_token",
                    "encrypted_refresh_token",
                    "token_expires_at",
                    "updated_at",
                ]
            )

    def get_access_token(self) -> str:
        """Retorna o access_token descriptografado (ou string vazia se ausente)."""
        if not self.encrypted_access_token:
            return ""
        return decrypt_secret(self.encrypted_access_token)

    def get_refresh_token(self) -> str:
        """Retorna o refresh_token descriptografado (ou string vazia se ausente)."""
        if not self.encrypted_refresh_token:
            return ""
        return decrypt_secret(self.encrypted_refresh_token)

    def is_token_expiring_soon(self, margin_seconds: int = 600) -> bool:
        """Indica se o token já expirou ou expira dentro da margem de segurança (padrão: 10 min)."""
        if not self.encrypted_access_token or not self.token_expires_at:
            return True
        threshold = timezone.now() + timedelta(seconds=int(margin_seconds))
        return threshold >= self.token_expires_at

    def record_api_error(self, error_message: str = "") -> None:
        """Incrementa erros consecutivos e aciona o circuit-breaker ao atingir 3 falhas."""
        self.consecutive_errors += 1
        if error_message:
            self.last_error_message = str(error_message)[:1000]
        if self.consecutive_errors >= self.CIRCUIT_BREAKER_THRESHOLD:
            self.is_paused_by_circuit_breaker = True
        if self.pk is not None:
            self.save(
                update_fields=[
                    "consecutive_errors",
                    "is_paused_by_circuit_breaker",
                    "last_error_message",
                    "updated_at",
                ]
            )

    def reset_circuit_breaker(self) -> None:
        """Zera a contagem de erros consecutivos, limpa último erro e reativa a conta."""
        self.consecutive_errors = 0
        self.is_paused_by_circuit_breaker = False
        self.last_error_message = ""
        if self.pk is not None:
            self.save(
                update_fields=[
                    "consecutive_errors",
                    "is_paused_by_circuit_breaker",
                    "last_error_message",
                    "updated_at",
                ]
            )

    def _to_local_datetime(self, now: datetime | None = None) -> datetime:
        """Normaliza o datetime de referência para o fuso local configurado no Django."""
        ref = now or timezone.now()
        if timezone.is_aware(ref):
            return timezone.localtime(ref)
        return ref

    def is_within_publish_window(self, now: datetime | None = None) -> bool:
        """
        Verifica se o horário local atual está dentro da janela segura de publicação.
        Se publish_window_enabled=False, retorna sempre True.
        Suporta janelas diurnas (start <= end, ex: 08h..21h) e noturnas que cruzam meia-noite (start > end, ex: 22h..06h).
        """
        if not self.publish_window_enabled:
            return True

        local_dt = self._to_local_datetime(now)
        hour = int(local_dt.hour)
        start_h = max(0, min(23, int(self.publish_window_start_hour or 0)))
        end_h = max(0, min(23, int(self.publish_window_end_hour or 0)))

        if start_h < end_h:
            return start_h <= hour < end_h
        if start_h > end_h:
            return hour >= start_h or hour < end_h
        return True

    def next_publish_window_start(self, now: datetime | None = None) -> datetime:
        """Retorna o próximo datetime local (com minutos e segundos zerados) em que a janela segura abrirá."""
        local_dt = self._to_local_datetime(now)
        start_h = max(0, min(23, int(self.publish_window_start_hour or 0)))
        candidate = local_dt.replace(
            hour=start_h,
            minute=0,
            second=0,
            microsecond=0,
        )
        if candidate <= local_dt:
            candidate = candidate + timedelta(days=1)
        return candidate
