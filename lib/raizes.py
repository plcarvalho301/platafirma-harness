"""raizes — as duas raizes de producao e a bancada declarada.

Producao mora em duas raizes e so nelas: a release (codigo imutavel) e a instancia
(segredos, dados, estado, logs). Todo caminho de producao deriva delas. A bancada
(onde se escreve codigo) nunca e lida por producao; so os verbos de bancada chamam
bancada(), que falha alto quando a conta nao declarou onde ela fica.

As variaveis de ambiente existem para teste apontar tudo para um diretorio temporario.
"""
from __future__ import annotations

import os
from pathlib import Path


def release_raiz() -> Path:
    return Path(os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma"))


def release() -> Path:
    """Atalhos estaveis da release no ar: <raiz>/current/<familia-curta>."""
    return Path(os.environ.get("PLATAFIRMA_RELEASE", str(release_raiz() / "current")))


def instancia() -> Path:
    return Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))


def arquivo_bancada() -> Path:
    return Path(os.environ.get("PLATAFIRMA_ARQUIVO_BANCADA", str(Path.home() / ".config" / "platafirma" / "bancada")))


class BancadaNaoDeclarada(RuntimeError):
    """A conta nao declarou a bancada; verbo de bancada sai 3."""


class BancadaProibida(RuntimeError):
    """A bancada cai dentro da release ou da instancia; verbo de bancada sai 4."""

    saida = 4


def validar_bancada(caminho: Path | str) -> Path:
    """Recusa bancada dentro de /opt, /srv, PF_RELEASE_RAIZ ou PLATAFIRMA_INSTANCIA."""
    alvo = Path(caminho)
    alvo_real = alvo.resolve(strict=False)
    for proibida in (Path("/opt"), Path("/srv"), release_raiz(), instancia()):
        if alvo.is_relative_to(proibida) or alvo_real.is_relative_to(proibida.resolve(strict=False)):
            raise BancadaProibida(
                f"recusa: bancada {alvo} dentro de {proibida} — a bancada fica fora da release e da instancia"
            )
    return alvo


def bancada() -> Path:
    valor = os.environ.get("PLATAFIRMA_BANCADA", "").strip()
    arq = arquivo_bancada()
    if not valor:
        try:
            linhas = arq.read_text(encoding="utf-8").splitlines()
        except OSError:
            linhas = []
        valor = linhas[0].strip() if linhas else ""
    if not valor:
        raise BancadaNaoDeclarada(
            f"bancada nao declarada: defina PLATAFIRMA_BANCADA ou escreva a raiz em {arq}")
    return validar_bancada(Path(valor))
