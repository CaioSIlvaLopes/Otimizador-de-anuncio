"""Models do Estúdio de Mídia v2: MediaAsset, ListingSourceImage, AudioTrack e StudioPreset."""
from django.db import models


class MediaAssetType(models.TextChoices):
    """Tipos de ativos de mídia produzidos pelo pipeline local."""

    WHITE_BG_COVER = "WHITE_BG_COVER", "Capa Fundo Branco 1200x1200"
    CUTOUT_PNG = "CUTOUT_PNG", "Recorte Transparente PNG"
    INFO_CARD_BENEFITS = "INFO_CARD_BENEFITS", "Card Informativo — Benefícios"
    INFO_CARD_SPECS = "INFO_CARD_SPECS", "Card Informativo — Ficha Técnica"
    INFO_CARD_PACKAGE = (
        "INFO_CARD_PACKAGE",
        "Card Informativo — Conteúdo da Embalagem",
    )
    INFO_CARD_COMPATIBILITY = (
        "INFO_CARD_COMPATIBILITY",
        "Card Informativo — Compatibilidade & Tabela",
    )
    VIDEO_VERTICAL_9_16 = "VIDEO_VERTICAL_9_16", "Vídeo Vertical 9:16"
    VIDEO_SQUARE_1_1 = "VIDEO_SQUARE_1_1", "Vídeo Quadrado 1:1"


# Alias de compatibilidade
AssetType = MediaAssetType


class MediaAssetStatus(models.TextChoices):
    """Estados de processamento de um ativo de mídia."""

    PENDING = "PENDING", "Pendente"
    PROCESSING = "PROCESSING", "Processando"
    READY = "READY", "Pronto"
    FAILED = "FAILED", "Falhou"


class MediaAsset(models.Model):
    """Ativo de mídia gerado localmente (rembg, Pillow, Playwright, FFmpeg) vinculado a uma proposta."""

    AssetType = MediaAssetType

    proposal = models.ForeignKey(
        "catalog.OptimizationProposal",
        on_delete=models.CASCADE,
        related_name="media_assets",
        verbose_name="Proposta de Otimização",
    )
    asset_type = models.CharField(
        "Tipo de Ativo",
        max_length=40,
        choices=MediaAssetType.choices,
    )
    status = models.CharField(
        "Status",
        max_length=20,
        choices=MediaAssetStatus.choices,
        default=MediaAssetStatus.PENDING,
    )
    file = models.FileField(
        "Arquivo Gerado",
        upload_to="studio/%Y/%m/%d/",
        blank=True,
        null=True,
    )
    external_media_id = models.CharField(
        "ID de Mídia no Marketplace",
        max_length=128,
        blank=True,
        help_text="Preenchido após upload da mídia no Mercado Livre / Shopee (Fase 4B).",
    )
    width = models.PositiveIntegerField(
        "Largura (px)",
        default=0,
    )
    height = models.PositiveIntegerField(
        "Altura (px)",
        default=0,
    )
    file_size_bytes = models.PositiveBigIntegerField(
        "Tamanho (bytes)",
        default=0,
    )
    metadata_json = models.JSONField(
        "Metadados",
        default=dict,
        blank=True,
    )
    error_message = models.TextField(
        "Mensagem de Erro",
        blank=True,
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
        verbose_name = "Ativo de Mídia"
        verbose_name_plural = "Ativos de Mídia"
        ordering = ["proposal", "id"]

    def __str__(self) -> str:
        return (
            f"{self.get_asset_type_display()} (#{self.pk}) — "
            f"Proposta #{self.proposal_id} [{self.status}]"
        )


class ListingSourceImage(models.Model):
    """Foto fonte adicional ou de ângulo específico vinculada a um Listing (Item 32)."""

    listing = models.ForeignKey(
        "catalog.Listing",
        related_name="source_images",
        on_delete=models.CASCADE,
        verbose_name="Anúncio",
    )
    image = models.ImageField(
        "Foto Fonte",
        upload_to="uploads/source/%Y/%m/%d/",
    )
    label = models.CharField(
        "Rótulo / Ângulo",
        max_length=80,
        blank=True,
        default="",
        help_text="Ex: Frente, Ângulo Detalhe, Acessórios",
    )
    is_primary = models.BooleanField(
        "Foto Principal",
        default=False,
    )
    created_at = models.DateTimeField(
        "Criado em",
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "Foto Fonte do Produto"
        verbose_name_plural = "Fotos Fonte do Produto"
        ordering = ["-is_primary", "id"]

    def __str__(self) -> str:
        tag = f" ({self.label})" if self.label else ""
        return f"Foto #{self.pk}{tag} — {self.listing.external_id}"


class AudioTrack(models.Model):
    """Trilha sonora de fundo (BGM MP3/WAV) reutilizável na biblioteca do Estúdio de Mídia (Item 32)."""

    name = models.CharField(
        "Nome da Trilha",
        max_length=100,
    )
    audio_file = models.FileField(
        "Arquivo de Áudio (MP3/WAV)",
        upload_to="uploads/bgm/%Y/%m/%d/",
    )
    created_at = models.DateTimeField(
        "Criado em",
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "Trilha Sonora BGM"
        verbose_name_plural = "Trilhas Sonoras BGM"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.name} (#{self.pk})"


class StudioPreset(models.Model):
    """Preset reutilizável de configurações de Capa, Cards e Vídeos do Estúdio de Mídia (Item 32)."""

    name = models.CharField(
        "Nome do Preset",
        max_length=80,
        unique=True,
    )
    card_theme = models.CharField(
        "Tema dos Cards",
        max_length=24,
        default="mp072_light",
    )
    rembg_model = models.CharField(
        "Modelo de Recorte (rembg)",
        max_length=40,
        default="silueta",
    )
    add_contact_shadow = models.BooleanField(
        "Sombra de Contato na Capa",
        default=True,
    )
    tts_voice = models.CharField(
        "Voz TTS PT-BR",
        max_length=64,
        default="pt-BR-FranciscaNeural",
    )
    tts_rate = models.CharField(
        "Velocidade TTS",
        max_length=12,
        default="+8%",
    )
    motion_style = models.CharField(
        "Estilo de Movimento",
        max_length=24,
        default="ken_burns",
    )
    bgm_track = models.ForeignKey(
        AudioTrack,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="presets",
        verbose_name="Trilha Sonora Padrão",
    )
    bgm_volume = models.FloatField(
        "Volume da Trilha BGM",
        default=0.12,
    )
    created_at = models.DateTimeField(
        "Criado em",
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "Preset de Estúdio"
        verbose_name_plural = "Presets de Estúdio"
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.card_theme} | {self.rembg_model})"
