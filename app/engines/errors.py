"""Traduz erros tecnicos (yt-dlp, Playwright, HTTP) para mensagens curtas em PT-BR."""
from __future__ import annotations

import re

# (padrao de busca, mensagem amigavel)
RULES: list[tuple[str, str]] = [
    (
        r"nao foi poss[íi]vel ler este v[íi]deo do tiktok|não foi poss[íi]vel ler este v[íi]deo do tiktok",
        "Não foi possível ler este vídeo do TikTok agora. "
        "Tente de novo em instantes ou use outro link.",
    ),
    (
        r"you do not have permission to view this post|log into an account that has access",
        "O TikTok pediu login para este vídeo (bloqueio anti-bot no servidor). "
        "Tente de novo em instantes ou use outro link.",
    ),
    (
        r"status code 10\d{3}|video not available, status code",
        "O TikTok recusou este vídeo para o servidor (anti-bot). "
        "Tente de novo em instantes ou use outro link.",
    ),
    (
        r"tiktok.*(captcha|verify)|unable to extract webpage data|blocked by tiktok",
        "O TikTok bloqueou o acesso automático a partir do servidor. "
        "Tente de novo em instantes ou use outro link.",
    ),
    (
        r"empty media response",
        "Post do Instagram indisponível: não está acessível publicamente "
        "(pode estar privado, removido ou com o link copiado incompleto).",
    ),
    (
        r"there is no video in this post|no video in this post",
        "Este post do Instagram é uma foto, não tem vídeo.",
    ),
    (
        r"login required|requires authentication|private post|is private|private account|login to confirm",
        "Conteúdo privado: só dá para baixar com login.",
    ),
    (
        r"failed to extract any player response|unable to extract player response",
        "O YouTube bloqueou o acesso a partir deste servidor (anti-bot). "
        "No plano gratuito do Render o IP é compartilhado e bloqueado. "
        "Adicione COOKIES_TEXT nas variáveis de ambiente do Render "
        "ou use outro link.",
    ),
    (
        r"no player url available|no video formats found|no formats found",
        "O YouTube bloqueou o acesso a partir deste servidor (anti-bot). "
        "No plano gratuito do Render o IP é compartilhado e bloqueado. "
        "Adicione COOKIES_TEXT nas variáveis de ambiente do Render "
        "ou use outro link.",
    ),
    (
        r"sign in to confirm|confirm your age|not a bot|captcha",
        "O site bloqueou o acesso automático (verificação anti-bot). "
        "Tente mais tarde ou use outro link.",
    ),
    (
        r"post not found|page not found|not available or|content is unavailable",
        "Link inválido ou conteúdo removido.",
    ),
    (
        r"unsupported url",
        "Esse site não é suportado pelo DESKMID.",
    ),
    (
        r"requested format is not available|format is not available",
        "Essa qualidade não existe nesse vídeo.",
    ),
    (
        r"http error 404|404 not found",
        "Conteúdo não encontrado (404).",
    ),
    (
        r"http error 429|too many requests",
        "Muitas requisições. Aguarde alguns instantes e tente de novo.",
    ),
    (
        r"http error 403|403 forbidden",
        "O site bloqueou a requisição (403). Tente novamente em instantes.",
    ),
    (
        r"timed out|timeout|timeouterror",
        "O servidor demorou demais para responder. Tente de novo.",
    ),
    (
        r"unable to download webpage|failed to resolve|getaddrinfo|name or service not known|connection refused",
        "Não consegui conectar no site. Confira o link e a internet.",
    ),
    (
        r"video unavailable|this video is no longer available|video is private",
        "Vídeo indisponível ou privado.",
    ),
]

# Trechos do yt-dlp que não interessam ao usuário final.
_BOILERPLATE = re.compile(
    r"(See\s+https://github\.com/yt-dlp.*$|Otherwise,?\s+if.*$|please report this issue.*$|"
    r"filling out the appropriate issue template.*$|Confirm your intent.*$)",
    re.IGNORECASE | re.DOTALL,
)


def _clean(text: str) -> str:
    """Remove o prefixo técnico e o FAQ do yt-dlp."""
    msg = (text or "").strip()
    msg = re.sub(r"^ERROR:\s*", "", msg, flags=re.IGNORECASE)
    msg = re.sub(r"^\[[^\]]+\]\s*[A-Za-z0-9_-]+:\s*", "", msg)
    msg = _BOILERPLATE.sub("", msg).strip()
    msg = re.sub(r"\s+", " ", msg)
    return msg


def friendly_error(text: str, hint: str = "") -> str:
    """Devolve uma mensagem curta e em português para o usuário."""
    raw = text or ""
    low = raw.lower()
    for pattern, message in RULES:
        if re.search(pattern, low):
            return message

    cleaned = _clean(raw)
    if not cleaned:
        return hint or "Não foi possível concluir a operação. Tente novamente."

    # corta frases longas e deixa no máximo ~180 caracteres
    for sep in (". Check if", ". See ", ". Otherwise", ". Please report", ". Confirm"):
        idx = cleaned.find(sep)
        if idx > 0:
            cleaned = cleaned[:idx]
    cleaned = cleaned.strip().rstrip(".")
    if len(cleaned) > 180:
        cleaned = cleaned[:177].rstrip() + "..."
    return cleaned or (hint or "Não foi possível analisar este link.")
