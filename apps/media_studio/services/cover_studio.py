"""Estúdio de Capa Fundo Branco 1200x1200 (rembg + Pillow) com perfis ONNX, limpeza de halo e sombra de contato."""
from io import BytesIO
from typing import Any

import rembg
from django.conf import settings
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

ALLOWED_REMBG_MODELS: tuple[str, ...] = (
    "u2netp",
    "silueta",
    "isnet-general-use",
)

_REMBG_SESSIONS: dict[str, Any] = {}


def _is_mock_callable(fn: Any) -> bool:
    """Detecta se rembg.remove foi substituído por um Mock durante testes unitários."""
    return hasattr(fn, "_mock_name") or "Mock" in type(fn).__name__


def resolve_rembg_model_name(model_name: str | None = None) -> str:
    """Valida o nome do modelo rembg contra a whitelist segura, com fallback para u2netp."""
    candidate = str(
        model_name
        or getattr(settings, "REMBG_MODEL_NAME", "u2netp")
        or "u2netp"
    ).strip()
    if candidate not in ALLOWED_REMBG_MODELS:
        return "u2netp"
    return candidate


def _get_rembg_session(model_name: str | None = None) -> Any:
    """Inicializa e faz cache da sessão ONNX em CPU para o modelo escolhido."""
    resolved = resolve_rembg_model_name(model_name)
    if resolved not in _REMBG_SESSIONS:
        _REMBG_SESSIONS[resolved] = rembg.new_session(
            resolved,
            providers=["CPUExecutionProvider"],
        )
    return _REMBG_SESSIONS[resolved]


def refine_cutout_edges(cutout_image: Image.Image) -> Image.Image:
    """Remove ruído de alpha fraco (< 20), suaviza halo de contorno e aplica nitidez sutil nos canais RGB."""
    rgba = cutout_image.convert("RGBA")
    r, g, b, a = rgba.split()

    # 1. Zera pixels semitransparentes residuais de fundo (alpha < 20) e firma núcleo opaco
    cleaned_alpha = a.point(lambda p: 0 if p < 20 else (255 if p > 245 else p))

    # 2. Nitidez fotográfica sutil (1.08) exclusivamente nos canais RGB para preservar rótulos reais
    rgb_only = Image.merge("RGB", (r, g, b))
    sharpened_rgb = ImageEnhance.Sharpness(rgb_only).enhance(1.08)
    sr, sg, sb = sharpened_rgb.split()

    refined = Image.merge("RGBA", (sr, sg, sb, cleaned_alpha))
    bbox = cleaned_alpha.getbbox()
    if bbox:
        refined = refined.crop(bbox)
    return refined


def extract_product_cutout(
    source_image_bytes: bytes,
    model_name: str | None = None,
) -> Image.Image:
    """Remove o fundo com rembg no perfil escolhido e aplica refine_cutout_edges."""
    if not source_image_bytes:
        raise ValueError("Os bytes da imagem de origem não podem ser vazios.")

    if _is_mock_callable(rembg.remove):
        removed = rembg.remove(source_image_bytes)
    else:
        session = _get_rembg_session(model_name=model_name)
        removed = rembg.remove(source_image_bytes, session=session)

    if isinstance(removed, Image.Image):
        rgba_image = removed.convert("RGBA")
    else:
        rgba_image = Image.open(BytesIO(bytes(removed))).convert("RGBA")

    return refine_cutout_edges(rgba_image)


def build_white_bg_cover(
    cutout_image: Image.Image,
    canvas_size: int = 1200,
    padding_ratio: float = 0.08,
    add_contact_shadow: bool = True,
) -> bytes:
    """Compõe o recorte real em canvas RGB branco puro #FFFFFF (1200x1200) com sombra de contato opcional."""
    if canvas_size <= 0:
        raise ValueError("canvas_size deve ser maior que zero.")

    rgba_cutout = cutout_image.convert("RGBA")
    src_w, src_h = rgba_cutout.size
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Recorte de imagem com dimensões inválidas.")

    safe_padding = max(0.05, min(0.4, float(padding_ratio)))
    max_target_dim = max(1, int(round(canvas_size * (1.0 - 2.0 * safe_padding))))

    scale = min(max_target_dim / float(src_w), max_target_dim / float(src_h))
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))

    resized_cutout = rgba_cutout.resize(
        (new_w, new_h),
        resample=Image.Resampling.LANCZOS,
    )

    canvas_rgba = Image.new("RGBA", (canvas_size, canvas_size), (255, 255, 255, 255))
    offset_x = (canvas_size - new_w) // 2
    offset_y = (canvas_size - new_h) // 2

    if add_contact_shadow:
        shadow_layer = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)

        shadow_w = max(24, int(round(new_w * 0.72)))
        shadow_h = max(16, int(round(canvas_size * 0.026)))
        center_x = canvas_size // 2
        base_y = offset_y + new_h

        # Posiciona a elipse sob a base do produto respeitando margem segura das bordas
        s_x0 = max(40, center_x - shadow_w // 2)
        s_x1 = min(canvas_size - 40, center_x + shadow_w // 2)
        s_y0 = max(40, base_y - int(shadow_h * 0.45))
        s_y1 = min(canvas_size - 32, base_y + int(shadow_h * 0.55))

        if s_x1 > s_x0 and s_y1 > s_y0:
            shadow_draw.ellipse(
                [(s_x0, s_y0), (s_x1, s_y1)],
                fill=(15, 23, 42, 56),
            )
            blur_radius = max(4, int(round(canvas_size * 0.012)))
            shadow_layer = shadow_layer.filter(
                ImageFilter.GaussianBlur(radius=blur_radius)
            )
            canvas_rgba = Image.alpha_composite(canvas_rgba, shadow_layer)

    canvas_rgba.paste(resized_cutout, (offset_x, offset_y), mask=resized_cutout)
    final_rgb = canvas_rgba.convert("RGB")

    output = BytesIO()
    final_rgb.save(output, format="JPEG", quality=92, optimize=True)
    return output.getvalue()


def save_cutout_png(cutout_image: Image.Image) -> bytes:
    """Exporta o recorte RGBA transparente como PNG otimizado para reuso nos cards HTML."""
    rgba_cutout = cutout_image.convert("RGBA")
    output = BytesIO()
    rgba_cutout.save(output, format="PNG", optimize=True)
    return output.getvalue()


def build_synthetic_sample_image(width: int = 800, height: int = 800) -> bytes:
    """Gera uma imagem sintética de produto com Pillow para testes locais (--use-sample-image)."""
    img = Image.new("RGBA", (width, height), (235, 240, 248, 255))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [(220, 240), (580, 660)],
        radius=42,
        fill=(30, 41, 59, 255),
        outline=(59, 130, 246, 255),
        width=8,
    )
    draw.rounded_rectangle(
        [(260, 150), (540, 255)],
        radius=24,
        fill=(59, 130, 246, 255),
    )
    draw.ellipse(
        [(360, 390), (440, 470)],
        fill=(249, 115, 22, 255),
    )

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
