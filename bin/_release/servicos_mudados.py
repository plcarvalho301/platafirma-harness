#!/usr/bin/env python3
"""Diz, por serviço de uma stack de pé, se a promoção o recria ou o mantém.

O serviço se mantém quando a composição, a imagem e a configuração que ele usa são as mesmas na
árvore de onde ele subiu e na que sobe agora. Na dúvida, recria.

Imprime uma linha por serviço: `manter` ou `recriar`, o nome e o motivo, separados por tabulação.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

_PRAZO_S = 60
_ROTULO = "com.docker.compose."
# Não mudam o contêiner: o Docker Compose também os deixa fora da conta que decide recriar.
_FORA_DA_COMPARACAO = ("build", "depends_on", "pull_policy")
_IMAGENS_POSTGRES = ("postgres:", "pgvector/pgvector:")
_INICIO_DO_POSTGRES = "/docker-entrypoint-initdb.d"


class Mudou(Exception):
    """O serviço precisa ser recriado; a mensagem é o motivo."""


@dataclass(frozen=True)
class Pedido:
    """A stack que sobe e de onde ela sobe."""

    projeto: str
    arvore: Path
    raiz: Path
    composes: tuple[str, ...]
    env_file: str = ""
    perfis: tuple[str, ...] = ()
    # Prefixo do nome provisório das imagens em uso, guardadas antes de uma construção.
    guardadas: str = ""
    # Prefixo do nome das imagens recém-construídas, quando não é o da produção.
    novas: str = ""
    # Pergunta só pelo que a revisão muda: o serviço doente se recria na produção, mas não mudou.
    so_a_revisao: bool = False


@dataclass(frozen=True)
class Composicao:
    """A composição já resolvida numa árvore, e a conta que o Docker Compose faz de cada serviço."""

    arvore: Path
    servicos: Mapping[str, Mapping[str, Any]]
    comuns: Mapping[str, Any]
    contas: Mapping[str, str] = field(default_factory=dict)


def _rodar(comando: Sequence[str], env: Mapping[str, str] | None = None) -> str:
    # O erro do Docker pode trazer valor de segredo, e por isso não sai daqui.
    try:
        feito = subprocess.run(
            list(comando), capture_output=True, text=True, timeout=_PRAZO_S, check=False, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Mudou(f"{' '.join(comando[:2])} não respondeu") from exc
    if feito.returncode != 0:
        raise Mudou(f"{' '.join(comando[:2])} saiu {feito.returncode}")
    return feito.stdout


def ler_composicao(pedido: Pedido, arvore: Path, *, com_contas: bool = False) -> Composicao:
    """Resolve a composição como ela é em `arvore`, com a sobreposição e os segredos de agora."""
    prefixo = f"{pedido.arvore}{os.sep}"
    comando = ["docker", "compose", "-p", pedido.projeto]
    for arquivo in pedido.composes:
        caminho = arquivo
        if arquivo.startswith(prefixo):
            caminho = str(arvore / arquivo.removeprefix(prefixo))
            if not Path(caminho).is_file():
                raise Mudou("a composição não existia na árvore de onde ele subiu")
        comando += ["-f", caminho]
    if pedido.env_file:
        comando += ["--env-file", pedido.env_file]
    for perfil in pedido.perfis:
        comando += ["--profile", perfil]
    env = {**os.environ, "PF_RELEASE_SHA": arvore.name}
    doc = json.loads(_rodar([*comando, "config", "--format", "json"], env))
    contas: dict[str, str] = {}
    if com_contas:
        for linha in _rodar([*comando, "config", "--hash", "*"], env).splitlines():
            nome, _, conta = linha.strip().partition(" ")
            contas[nome] = conta.strip()
    comuns = {k: doc.get(k) or {} for k in ("networks", "volumes", "configs", "secrets")}
    return Composicao(arvore, doc.get("services") or {}, comuns, contas)


def conteineres_de_pe(projeto: str) -> dict[str, list[dict[str, Any]]]:
    """Os contêineres em execução do projeto, pelo nome do serviço."""
    filtros = ["--filter", f"label={_ROTULO}project={projeto}", "--filter", "status=running"]
    ids = _rodar(["docker", "ps", "-q", "--no-trunc", *filtros]).split()
    achados: dict[str, list[dict[str, Any]]] = {}
    for conteiner in json.loads(_rodar(["docker", "inspect", *ids])) if ids else []:
        rotulos = conteiner["Config"].get("Labels") or {}
        if rotulos.get(f"{_ROTULO}oneoff") != "True":
            achados.setdefault(rotulos.get(f"{_ROTULO}service", ""), []).append(conteiner)
    return achados


def _conteudo_da_imagem(referencia: str) -> tuple[Any, dict[str, Any]]:
    """As camadas e a configuração da imagem, sem os rótulos em que o Compose diz quem a construiu."""
    saida = _rodar(
        ["docker", "image", "inspect", "--format", "{{json .RootFS}}\n{{json .Config}}", referencia]
    )
    camadas, config = (json.loads(linha) for linha in saida.splitlines())
    rotulos = config.get("Labels") or {}
    config["Labels"] = {k: v for k, v in rotulos.items() if not k.startswith(_ROTULO)}
    return camadas, config


def _iguais(antes: Path, depois: Path) -> bool:
    """Diz se dois arquivos, ou duas pastas inteiras, têm o mesmo conteúdo."""
    if antes.is_file() and depois.is_file():
        return filecmp.cmp(antes, depois, shallow=False)
    if not (antes.is_dir() and depois.is_dir()):
        return False
    nomes = {p.name for p in antes.iterdir()}
    if nomes != {p.name for p in depois.iterdir()}:
        return False
    return all(_iguais(antes / nome, depois / nome) for nome in nomes)


def _roteiro_de_base_nova(servico: Mapping[str, Any], volume: Mapping[str, Any]) -> bool:
    """O Postgres só lê esta pasta ao criar a base: mudá-la não muda a base que já existe."""
    destino = str(volume.get("target") or "").rstrip("/")
    return str(servico.get("image") or "").startswith(_IMAGENS_POSTGRES) and (
        destino == _INICIO_DO_POSTGRES or destino.startswith(f"{_INICIO_DO_POSTGRES}/")
    )


def _sem_a_revisao(servico: Mapping[str, Any], arvore: Path) -> dict[str, Any]:
    """O serviço sem o que muda a cada revisão: a etiqueta da imagem e a pasta da árvore."""
    limpo = {k: v for k, v in servico.items() if k not in _FORA_DA_COMPARACAO}
    imagem = str(limpo.get("image") or "")
    if imagem.endswith(f":{arvore.name}"):
        limpo["image"] = imagem.removesuffix(arvore.name)
    volumes = []
    for volume in servico.get("volumes") or []:
        origem = Path(str(volume.get("source") or ""))
        if volume.get("type") == "bind" and origem.is_relative_to(arvore):
            volume = {**volume, "source": f"<arvore>/{origem.relative_to(arvore)}"}
        volumes.append(volume)
    limpo["volumes"] = volumes
    return limpo


def _conferir_pastas(
    pedido: Pedido, servico: Mapping[str, Any], antiga: Path, de_pe_desde: float
) -> None:
    for volume in servico.get("volumes") or []:
        if volume.get("type") != "bind" or _roteiro_de_base_nova(servico, volume):
            continue
        origem = Path(str(volume.get("source") or ""))
        if origem.is_relative_to(pedido.arvore):
            if not _iguais(antiga / origem.relative_to(pedido.arvore), origem):
                raise Mudou(f"mudou {origem.relative_to(pedido.arvore)}")
        elif origem.is_relative_to(pedido.raiz) and origem != pedido.raiz / "projecoes":
            raise Mudou("lê a release por fora da árvore da stack")
        elif origem.is_file() and origem.stat().st_mtime > de_pe_desde:
            raise Mudou(f"mudou {origem.name} na instância")


class Comparacao:
    """Compara o que está de pé com o que sobe, lendo cada árvore antiga uma vez só."""

    def __init__(self, pedido: Pedido) -> None:
        self._pedido = pedido
        self._nova = ler_composicao(pedido, pedido.arvore)
        self._de_pe = conteineres_de_pe(pedido.projeto)
        self._antiga = cache(lambda arvore: ler_composicao(pedido, arvore, com_contas=True))

    def decidir(self) -> list[tuple[str, str]]:
        """Cada serviço com o motivo de recriá-lo, vazio quando ele se mantém."""
        motivos: dict[str, str] = {}
        for nome in sorted(self._nova.servicos):
            try:
                self._conferir(nome)
                motivos[nome] = ""
            except Mudou as motivo:
                motivos[nome] = str(motivo)
            except (KeyError, OSError, TypeError, ValueError) as exc:
                motivos[nome] = f"não consegui comparar ({type(exc).__name__})"
        for nome, servico in self._nova.servicos.items():
            dono = str(servico.get("network_mode") or "").removeprefix("service:")
            if not motivos[nome] and motivos.get(dono):
                motivos[nome] = f"usa a rede de {dono}, que se recria"
        return list(motivos.items())

    def _conferir(self, nome: str) -> None:
        servico = self._nova.servicos[nome]
        de_pe = self._de_pe.get(nome) or []
        replicas = servico.get("scale") or (servico.get("deploy") or {}).get("replicas") or 1
        if len(de_pe) != replicas:
            raise Mudou("não está de pé por inteiro")
        for conteiner in de_pe:
            self._conferir_conteiner(nome, servico, conteiner)

    def _conferir_conteiner(
        self, nome: str, servico: Mapping[str, Any], conteiner: Mapping[str, Any]
    ) -> None:
        pedido, rotulos = self._pedido, conteiner["Config"]["Labels"]
        estado = conteiner["State"]
        doente = (estado.get("Health") or {}).get("Status") == "unhealthy"
        if doente and not pedido.so_a_revisao:
            raise Mudou("está de pé, mas doente")
        antiga = self._arvore_do_conteiner(rotulos)
        if antiga == pedido.arvore:
            raise Mudou("a mesma revisão foi pedida de novo")
        antes = self._antiga(antiga)
        # A conta igual diz que ele subiu da árvore antiga com a sobreposição e os segredos de agora.
        if antes.contas.get(nome) != rotulos.get(f"{_ROTULO}config-hash"):
            raise Mudou("mudou a configuração da instância ou um segredo")
        if antes.comuns != self._nova.comuns:
            raise Mudou("mudou rede, volume ou segredo da composição")
        if _sem_a_revisao(antes.servicos[nome], antiga) != _sem_a_revisao(servico, pedido.arvore):
            raise Mudou("mudou a composição")
        self._conferir_imagem(nome, servico, conteiner)
        inicio = datetime.fromisoformat(estado["StartedAt"]).timestamp()
        _conferir_pastas(pedido, servico, antiga, inicio)

    def _arvore_do_conteiner(self, rotulos: Mapping[str, str]) -> Path:
        familia = self._pedido.arvore.parent
        pasta = Path(rotulos.get(f"{_ROTULO}project.working_dir", ""))
        if not pasta.is_relative_to(familia) or pasta == familia:
            raise Mudou("não subiu de uma árvore da release")
        return familia / pasta.relative_to(familia).parts[0]

    def _conferir_imagem(
        self, nome: str, servico: Mapping[str, Any], conteiner: Mapping[str, Any]
    ) -> None:
        construida = bool(servico.get("build"))
        em_uso = conteiner["Image"]
        if construida and self._pedido.guardadas:
            em_uso = f"{self._pedido.guardadas}-{nome}"
        nova = servico.get("image") or f"{self._pedido.projeto}-{nome}"
        if construida and self._pedido.novas:
            nova = f"{self._pedido.novas}-{nome}"
        if _conteudo_da_imagem(em_uso) != _conteudo_da_imagem(nova):
            raise Mudou("mudou a imagem")


def main(argv: Sequence[str] | None = None) -> int:
    """Imprime a decisão de cada serviço; sai 3 quando não dá para comparar nada."""
    parser = argparse.ArgumentParser(description="Diz que serviços da stack a promoção recria.")
    parser.add_argument("--projeto", required=True)
    parser.add_argument("--arvore", required=True, type=Path)
    parser.add_argument("--raiz", required=True, type=Path)
    parser.add_argument("--compose", required=True, action="append")
    parser.add_argument("--env-file", default="")
    parser.add_argument("--profile", action="append", default=[])
    parser.add_argument("--guardadas", default="")
    parser.add_argument("--novas", default="")
    parser.add_argument("--so-a-revisao", action="store_true")
    args = parser.parse_args(argv)
    pedido = Pedido(
        projeto=args.projeto,
        arvore=args.arvore,
        raiz=args.raiz,
        composes=tuple(args.compose),
        env_file=args.env_file,
        perfis=tuple(args.profile),
        guardadas=args.guardadas,
        novas=args.novas,
        so_a_revisao=args.so_a_revisao,
    )
    try:
        decisoes = Comparacao(pedido).decidir()
    except (Mudou, KeyError, OSError, ValueError) as exc:
        print(f"comparação da stack: {exc if isinstance(exc, Mudou) else type(exc).__name__}", file=sys.stderr)
        return 3
    for nome, motivo in decisoes:
        print(f"{'recriar' if motivo else 'manter'}\t{nome}\t{motivo or 'nada mudou nele'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
