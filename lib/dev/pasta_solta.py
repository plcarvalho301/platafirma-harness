# componente: componente:verbo-repo
"""Pasta solta: pasta sem git da conta `claudinho` que o verbo `dev` atende como bancada.

- O nome curto e o caminho de cada pasta moram num arquivo da conta da porta, ao lado da declaração
  da raiz da bancada, e mudam pela própria porta (`dev abrir bancada pasta:<nome> <caminho>`).
- Quem toca o disco é `pasta_na_conta.py`, executado como `claudinho` pela regra de sudo que a casa
  já tem: a pasta fica com o dono que tinha, e nenhuma permissão muda.
"""
from __future__ import annotations

import fcntl
import json
import os
import pwd
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from isolacao.exec_conta import argv_sob_conta, erro_de_conta

from .bancada import (
    OpcoesBuscaTexto,
    OpcoesGravacao,
    OpcoesLeituraArquivo,
    ResultadoOperacao,
)
from .pastas_declaradas import PREFIXO, arquivo_de_pastas, ler_declaradas
from .portas import DetalheErro, ErroDev

CONTA = "claudinho"
ATOS_COM_PASTA = frozenset({"abrir", "ler", "listar", "gravar", "retirar"})
_PROGRAMA = Path(__file__).resolve().with_name("pasta_na_conta.py")
_PRAZO_S = 90
_RE_NOME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


def recusar_ato_de_git(ato: str, pasta: str) -> ErroDev:
    """Recusa do ato que depende de git, ou que recolhe bancada, sobre pasta solta."""
    return ErroDev(
        2,
        "pasta-sem-git",
        DetalheErro(
            onde=f"dev {ato}",
            recebido=pasta,
            regra="Pasta solta não tem git, e o dev nunca a recolhe nem apaga.",
            cura="Em pasta solta valem abrir, listar, ler, gravar e retirar.",
            proximo=f"dev listar bancada {pasta}",
            fatos={"ato": ato, "pasta": pasta},
        ),
    )


class PastasSoltas:
    """Atende na pasta solta os mesmos métodos que `ServicoBancada` atende na bancada de git."""

    def __init__(self, *, env: Mapping[str, str], cadeira: str) -> None:
        self._env = env
        self._cadeira = cadeira

    def abrir(
        self, pasta: str, caminho: str | None, *, pedido: str | None = None, modo_teste: bool = False
    ) -> ResultadoOperacao:
        """Declara a pasta, ou troca o caminho do nome já declarado."""
        del pedido  # a repetição já é segura: declarar o mesmo caminho não muda nada
        nome = pasta.removeprefix(PREFIXO)
        if modo_teste or not caminho or not _RE_NOME.fullmatch(nome):
            raise ErroDev(
                2,
                "forma-invalida",
                DetalheErro(
                    onde="dev abrir",
                    recebido=f"{pasta} {caminho or ''}".strip(),
                    regra="A forma é 'dev abrir bancada pasta:<nome> <caminho>', com nome em minúsculas, números e hífen.",
                    cura="Informe um nome curto e o caminho absoluto da pasta. O ato 'dev listar pasta' mostra os caminhos.",
                    proximo="dev listar pasta",
                ),
            )
        real = self._na_conta("validar", caminho).dados["caminho"]
        arquivo = arquivo_de_pastas(self._env)
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        with arquivo.with_name(arquivo.name + ".trava").open("w") as trava:
            fcntl.flock(trava, fcntl.LOCK_EX)
            declaradas = ler_declaradas(self._env)
            anterior = declaradas.get(nome, {}).get("caminho")
            if anterior != real:
                declaradas[nome] = {
                    "caminho": real,
                    "declarada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "cadeira": self._cadeira,
                }
                novo = arquivo.with_name(f"{arquivo.name}.{os.getpid()}.tmp")
                novo.write_text(
                    json.dumps({"pastas": declaradas}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                novo.replace(arquivo)
        situacao = "já declarada" if anterior == real else "caminho trocado" if anterior else "declarada"
        linhas = [f"pasta: {real}"]
        if anterior and anterior != real:
            linhas.append(f"antes: {anterior}")
        return ResultadoOperacao(
            primeira_linha=f"{pasta} · {situacao}",
            linhas=tuple(linhas),
            dados={"pasta": nome, "caminho": real, "anterior": anterior, "situacao": situacao},
        )

    def achar(self, termo: str | None) -> ResultadoOperacao:
        """Mostra as pastas da conta, com caminho, tamanho e data, sem abrir arquivo."""
        nomes = {d["caminho"]: nome for nome, d in ler_declaradas(self._env).items()}
        return self._na_conta("achar", None, termo=termo, declaradas=nomes)

    def ler_bancada(self, pasta: str, _card: str | None) -> ResultadoOperacao:
        """Pasta solta não tem ponta de ramo: ler pede o arquivo."""
        raise ErroDev(
            2,
            "forma-invalida",
            DetalheErro(
                onde="dev ler",
                recebido=pasta,
                regra="Em pasta solta, ler pede o caminho do arquivo ou --termo.",
                cura="Liste a pasta e informe o caminho de um arquivo.",
                proximo=f"dev listar bancada {pasta}",
            ),
        )

    def ler_arquivo(
        self, pasta: str, _card: str | None, caminho: str, opcoes: OpcoesLeituraArquivo
    ) -> ResultadoOperacao:
        """Lê um arquivo de texto da pasta."""
        self._recusar_versao(pasta, opcoes.versao)
        return self._na_pasta("ler", pasta, caminho=caminho, opcoes=asdict(opcoes))

    def procurar(self, pasta: str, _card: str | None, opcoes: OpcoesBuscaTexto) -> ResultadoOperacao:
        """Procura termo nos arquivos de texto da pasta."""
        self._recusar_versao(pasta, opcoes.versao)
        return self._na_pasta("procurar", pasta, opcoes=asdict(opcoes))

    def listar(self, pasta: str, _card: str | None = None, caminho: str | None = None) -> ResultadoOperacao:
        """Lista os arquivos da pasta, com tamanho e data."""
        return self._na_pasta("listar", pasta, caminho=caminho)

    def gravar(
        self, pasta: str, _card: str | None, caminho: str, conteudo: str, opcoes: OpcoesGravacao
    ) -> ResultadoOperacao:
        """Grava um arquivo de texto na pasta."""
        return self._na_pasta("gravar", pasta, caminho=caminho, conteudo=conteudo, opcoes=asdict(opcoes))

    def retirar(self, pasta: str, _card: str | None, caminho: str) -> ResultadoOperacao:
        """Remove um arquivo da pasta."""
        return self._na_pasta("retirar", pasta, caminho=caminho)

    @staticmethod
    def _recusar_versao(pasta: str, versao: str | None) -> None:
        if versao is not None:
            raise recusar_ato_de_git("ler --versao", pasta)

    def _na_pasta(self, operacao: str, pasta: str, **campos: Any) -> ResultadoOperacao:
        declarada = ler_declaradas(self._env).get(pasta.removeprefix(PREFIXO))
        if declarada is None:
            raise ErroDev(
                1,
                "pasta-nao-declarada",
                DetalheErro(
                    onde="pasta",
                    recebido=pasta,
                    regra="O nome da pasta solta precisa estar declarado.",
                    cura="Ache o caminho com 'dev listar pasta' e declare com 'dev abrir bancada pasta:<nome> <caminho>'.",
                    proximo="dev listar pasta",
                    fatos={"pasta": pasta},
                ),
            )
        return self._na_conta(operacao, declarada["caminho"], pasta=pasta, **campos)

    def _na_conta(self, operacao: str, raiz: str | None, **campos: Any) -> ResultadoOperacao:
        argv = [sys.executable, "-I", str(_PROGRAMA)]
        if pwd.getpwuid(os.geteuid()).pw_name != CONTA:
            # Só o mínimo atravessa: o ambiente da porta tem credencial, e o argv aparece no `ps`.
            ambiente = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": f"/home/{CONTA}"}
            argv = argv_sob_conta(argv, CONTA, ambiente)
        pedido = json.dumps({"operacao": operacao, "raiz": raiz, "campos": campos})
        try:
            proc = subprocess.run(
                argv, input=pedido, capture_output=True, text=True, check=False, cwd="/", timeout=_PRAZO_S
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise self._sem_resposta(str(exc)) from exc
        if proc.returncode != 0:
            raise self._sem_resposta(erro_de_conta(proc.returncode, proc.stderr) or proc.stderr.strip()[-300:])
        resposta = json.loads(proc.stdout)
        if "erro" in resposta:
            erro = resposta["erro"]
            raise ErroDev(erro.pop("saida"), erro.pop("codigo"), DetalheErro(**erro))
        return ResultadoOperacao(
            primeira_linha=resposta["primeira_linha"], linhas=tuple(resposta["linhas"]), dados=resposta["dados"]
        )

    @staticmethod
    def _sem_resposta(motivo: str) -> ErroDev:
        return ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde=f"conta {CONTA}",
                recebido=motivo,
                regra="A pasta solta é atendida por um processo da conta claudinho.",
                cura="Confira a regra de sudo da conta da porta para claudinho.",
                fatos={"dependencia": f"conta {CONTA}"},
            ),
        )
