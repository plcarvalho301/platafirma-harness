"""vistas_leitura — cliente interno somente leitura de vistas de canal (card #5201).

Implementa o adaptador injetável `EnviarPortaFn` para `ClientePortaDasTelas` das quatro telas
do servidor das telas (`tela:hub`, `tela:lousa`, `tela:casa` e `tela:figuras`):

- valida cada ato (unitário ou em lote, até 12 itens) contra `projecoes/current/vistas-canal.json`,
  exigindo `escrita: false` (e subcomando `listar` ou `ler` em atos duais);
- no estado `cheio`, executa `bin/<verbo>` sob o sujeito humano autenticado (`PF_SUJEITO` /
  `PLATAFIRMA_SUJEITO`) dentro do prazo monotônico restante, sem tocar em `porta-telas.socket`;
- nos estados raros (`vazio`, `carregando`, `erro`, `velho`), devolve envelopes contratuais fixos
  previamente validados contra `vistas-canal.json`, sem acionar os serviços de produção;
- registra a trilha completa de atos lidos e de violações barradas (HTTP 403), garantindo que
  qualquer tentativa de escrita capturada silenciosamente pela tela ainda gere falha bloqueante.
"""
from __future__ import annotations

import html
import json
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .coleta_visual import _resolver_binario_verbo, exigir_sujeito_visual

_REGRA_VISTAS = "politica:0001 · politica:0004 · 2026.5180.r3"
VERSAO_PROJECAO_VISTAS = 1
TETO_LOTE_VISTAS = 12
SUBCOMANDOS_LEITURA_DUAL = frozenset({"listar", "ler"})
ATOS_PROIBIDOS_CANAL = frozenset({("motor", "trocar")})
UUID_FIGURA_CONTRATUAL = "01900000-0000-7000-8000-000000000001"
UUID_DIAGRAMA_CONTRATUAL = "01900000-0000-7000-8000-000000000002"
_DIAGRAMA_CONTRATUAL = (
    '<mxfile><diagram id="p1" name="Leitura"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
    '<mxCell id="tela" value="Tela" vertex="1" parent="1">'
    '<mxGeometry x="20" y="20" width="120" height="60" as="geometry"/></mxCell>'
    '<mxCell id="porta" value="Porta" vertex="1" parent="1">'
    '<mxGeometry x="260" y="20" width="120" height="60" as="geometry"/></mxCell>'
    '<mxCell id="le" value="lê" edge="1" parent="1" source="tela" target="porta">'
    '<mxGeometry relative="1" as="geometry"/></mxCell></root></mxGraphModel></diagram></mxfile>'
)
HORA_CONTRATUAL_VELHO = "11:45"

_ENV_CLAVE_REMOVIDAS = (
    "PF_TURNO_TEXTO",
    "PLATAFIRMA_TURNO_TEXTO",
    "PF_CADEIRA",
    "PLATAFIRMA_CADEIRA",
)


@dataclass(frozen=True, slots=True)
class RegistroAtoLido:
    """Um ato de leitura executado ou atendido por envelope contratual na rodada."""

    vista: str
    verbo: str
    ato: str
    args: tuple[str, ...]
    estado: str
    modo: str
    exit_code: int
    status_http: int

    def como_dict(self) -> dict[str, Any]:
        return {
            "vista": self.vista,
            "verbo": self.verbo,
            "ato": self.ato,
            "args": list(self.args),
            "estado": self.estado,
            "modo": self.modo,
            "exit_code": self.exit_code,
            "status_http": self.status_http,
        }


@dataclass(frozen=True, slots=True)
class ViolacaoVista:
    """Tentativa de escrita ou ato fora da vista barrado no cliente interno."""

    vista: str
    verbo: str
    ato: str
    args: tuple[str, ...]
    motivo: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "vista": self.vista,
            "verbo": self.verbo,
            "ato": self.ato,
            "args": list(self.args),
            "motivo": self.motivo,
        }


def _recusa_vistas(
    recebido: str,
    cura: str,
    *,
    saida: int = 3,
    codigo: str = "dependencia-sem-resposta",
    onde: str = "vistas-canal",
) -> Recusa:
    return Recusa(
        saida=saida,
        codigo=codigo,
        onde=onde,
        recebido=sanitizar_recebido(recebido),
        regra=_REGRA_VISTAS,
        cura=cura,
    )


def resolver_caminho_vistas_canal(
    *,
    release_raiz: Path,
    env: Mapping[str, str],
    caminho_override: Path | None = None,
) -> Path:
    """Resolve `projecoes/current/vistas-canal.json` respeitando `PF_PROJECOES_DIR`."""
    if caminho_override is not None:
        return Path(caminho_override)
    override_dir = (env.get("PF_PROJECOES_DIR") or "").strip()
    if override_dir:
        return Path(override_dir) / "current" / "vistas-canal.json"
    return release_raiz / "projecoes" / "current" / "vistas-canal.json"


def carregar_vistas_canal(caminho: Path) -> dict[str, dict[str, Any]]:
    """Lê e valida a projeção `vistas-canal.json` (saída 3 em ausência ou erro)."""
    if not caminho.is_file():
        raise _recusa_vistas(
            str(caminho),
            f"projeção vistas-canal.json ausente em {caminho}",
        )
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _recusa_vistas(
            str(caminho),
            f"projeção vistas-canal.json ilegível em {caminho}: {exc}",
        ) from exc
    if not isinstance(bruto, dict):
        raise _recusa_vistas(str(caminho), "raiz de vistas-canal.json não é objeto JSON")
    versao = bruto.get("versao_formato")
    if isinstance(versao, bool) or versao != VERSAO_PROJECAO_VISTAS:
        raise _recusa_vistas(
            str(caminho),
            f"versao_formato={versao!r} incompatível em vistas-canal.json (esperado {VERSAO_PROJECAO_VISTAS})",
        )
    vistas = bruto.get("vistas")
    if not isinstance(vistas, dict) or not vistas:
        raise _recusa_vistas(str(caminho), "mapa 'vistas' ausente ou vazio em vistas-canal.json")
    saida: dict[str, dict[str, Any]] = {}
    for slug, definicao in vistas.items():
        if isinstance(slug, str) and isinstance(definicao, dict):
            saida[slug] = definicao
    return saida


def _extrair_subcomando_posicional(args: Sequence[str]) -> str | None:
    for arg in args:
        s = str(arg or "").strip()
        if not s:
            continue
        if s.startswith("-"):
            continue
        return s
    return None


def validar_ato_somente_leitura(
    vistas: Mapping[str, Mapping[str, Any]],
    vista: str,
    verbo: str,
    ato: str,
    args: Sequence[str],
    *,
    turno_texto: str = "",
    stdin: str | None = None,
) -> tuple[bool, str]:
    """Confere se `(verbo, ato, args)` é leitura autorizada na `vista` de `vistas-canal.json`."""
    vista_limpa = vista.strip()
    verbo_limpo = verbo.strip().lower()
    ato_limpo = ato.strip().lower()
    if (verbo_limpo, ato_limpo) in ATOS_PROIBIDOS_CANAL:
        return False, f"ato proibido no canal: {verbo_limpo} {ato_limpo}"
    if turno_texto.strip():
        return False, f"turno_texto de escrita recusado em modo somente leitura ({verbo_limpo} {ato_limpo})"
    if stdin is not None and str(stdin).strip():
        return False, f"entrada padrão de escrita recusada em modo somente leitura ({verbo_limpo} {ato_limpo})"

    def_vista = vistas.get(vista_limpa)
    if not isinstance(def_vista, Mapping):
        return False, f"vista '{vista_limpa}' não declarada em vistas-canal.json"
    atos = def_vista.get("atos")
    if not isinstance(atos, list):
        return False, f"vista '{vista_limpa}' sem lista de atos em vistas-canal.json"

    sub_enviado = _extrair_subcomando_posicional(args)
    candidatos = [
        item
        for item in atos
        if isinstance(item, Mapping)
        and str(item.get("verbo") or "").strip().lower() == verbo_limpo
        and str(item.get("ato") or "").strip().lower() == ato_limpo
    ]
    if not candidatos:
        return False, f"ato '{verbo_limpo} {ato_limpo}' fora da lista fechada de '{vista_limpa}'"

    for entry in candidatos:
        sub_decl = entry.get("subcomando")
        sub_decl_str = str(sub_decl).strip().lower() if isinstance(sub_decl, str) and sub_decl.strip() else None
        if sub_decl_str is not None and (sub_enviado is None or sub_enviado.lower() != sub_decl_str):
            continue
        if bool(entry.get("escrita")):
            return False, f"ato de escrita '{verbo_limpo} {ato_limpo}' recusado na conferência visual"
        modo = str(entry.get("modo") or "").strip().lower()
        if modo == "leitura|escrita":
            if sub_enviado is None or sub_enviado.lower() not in SUBCOMANDOS_LEITURA_DUAL:
                return (
                    False,
                    f"ato dual '{verbo_limpo} {ato_limpo}' exige subcomando de leitura ({', '.join(sorted(SUBCOMANDOS_LEITURA_DUAL))})",
                )
        return True, ""

    subs_validos = [str(e.get("subcomando")) for e in candidatos if e.get("subcomando")]
    return (
        False,
        f"subcomando {sub_enviado!r} fora do contrato de '{verbo_limpo} {ato_limpo}' em '{vista_limpa}' (permitidos: {', '.join(subs_validos)})",
    )


def _envelope_ok(obj: Any) -> tuple[int, dict[str, Any]]:
    texto = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return 200, {"exit_code": 0, "stdout": {"texto": texto}, "stderr": {"texto": ""}}


def _envelope_erro_servico(motivo: str) -> tuple[int, dict[str, Any]]:
    return 503, {"erro": motivo}


# Matriz declarativa dos atos atendidos por envelopes contratuais nos estados raros.
# Cada entrada é validada contra `vistas-canal.json` na abertura do cliente.
_ATOS_ENVELOPES_CONTRATUAIS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("hub", "ops", "listar", ("instancia", "telas", "--json")),
    ("hub", "preferencia", "ler", ("tema", "--json")),
    ("hub", "tarefas", "listar", ("--visao", "espera-dono", "--limite", "200", "--json")),
    ("lousa", "persona", "listar", ("--json",)),
    ("lousa", "fila", "status", ("--todas", "--json")),
    ("lousa", "fila", "ler", ("engenharia", "--tudo", "--json")),
    ("lousa", "sessao", "listar", ("--json",)),
    ("lousa", "tarefas", "listar", ("--campos", "chave,titulo", "--incluir-ideias", "--limite", "200", "--json")),
    ("lousa", "expediente", "ler", ("lousa", "--cadeira", "engenharia", "--json")),
    ("lousa", "busca", "listar", ("desenho", "--json")),
    ("casa", "busca", "ler", ("shape:shape", "--fichas", "--json")),
    ("casa", "busca", "consultar", ("tela", "--json")),
    ("casa", "tarefas", "listar", ("insumo", "--estado", "em-escrita", "--limite", "200", "--json")),
    ("casa", "preferencia", "ler", ("vistas", "--json")),
    ("figuras", "busca", "ler", (f"desenho:{UUID_FIGURA_CONTRATUAL}", "--json")),
    ("figuras", "busca", "ler", (f"desenho:{UUID_DIAGRAMA_CONTRATUAL}", "--json")),
)


def validar_envelopes_contra_vistas(
    vistas: Mapping[str, Mapping[str, Any]],
    *,
    vista_alvo: str | None = None,
) -> None:
    """Valida todos os envelopes contratuais raros contra `vistas-canal.json` antes de servir."""
    for vista, verbo, ato, args in _ATOS_ENVELOPES_CONTRATUAIS:
        if vista_alvo is not None and vista not in (vista_alvo, "hub"):
            continue
        if vista not in vistas:
            raise _recusa_vistas(
                vista,
                f"vista '{vista}' exigida pelos envelopes contratuais ausente em vistas-canal.json",
                onde="envelopes-vistas",
            )
        ok, motivo = validar_ato_somente_leitura(vistas, vista, verbo, ato, args)
        if not ok:
            raise _recusa_vistas(
                f"{vista}:{verbo} {ato}",
                f"envelope contratual incompatível com vistas-canal.json: {motivo}",
                onde="envelopes-vistas",
            )


def _html_figura_contratual() -> str:
    return (
        "<!doctype html><html lang=\"pt-BR\"><head><meta charset=\"utf-8\">"
        "<title>Figura contratual</title></head>"
        "<body><svg viewBox=\"0 0 360 120\" width=\"360\" height=\"120\" role=\"img\" aria-label=\"Fluxo de leitura\">"
        "<rect x=\"12\" y=\"24\" width=\"130\" height=\"64\" rx=\"6\" fill=\"#e8edf2\" stroke=\"#2c3e50\"/>"
        "<text x=\"77\" y=\"60\" text-anchor=\"middle\" font-size=\"14\" fill=\"#1b2631\">Servidor local</text>"
        "<line x1=\"142\" y1=\"56\" x2=\"214\" y2=\"56\" stroke=\"#2c3e50\" stroke-width=\"2\"/>"
        "<rect x=\"214\" y=\"24\" width=\"134\" height=\"64\" rx=\"6\" fill=\"#e8edf2\" stroke=\"#2c3e50\"/>"
        "<text x=\"281\" y=\"60\" text-anchor=\"middle\" font-size=\"14\" fill=\"#1b2631\">Contrato leitura</text>"
        "</svg></body></html>"
    )


def _catalogo_yaml_contratual(*, vazio: bool) -> dict[str, str]:
    if vazio:
        return {"classe": "shape", "yaml": "classes: []\n"}
    return {
        "classe": "shape",
        "yaml": (
            "classes:\n"
            "- slug: componente\n"
            "  rotulo: Componente\n"
            "  definicao: Peça de software declarada no catálogo da casa.\n"
            "  categoria: coisa\n"
            "  estrato: tecnico\n"
            "  capacidade: capacidade:arquitetura\n"
            "  instanciavel: true\n"
            "  fechada: true\n"
            "  versao: 01900000-0000-7000-8000-000000000010\n"
            "  fichas: 2\n"
            "- slug: tela\n"
            "  rotulo: Tela\n"
            "  definicao: Superfície de navegador que expõe uma parte da casa.\n"
            "  categoria: coisa\n"
            "  estrato: negocio\n"
            "  capacidade: capacidade:canais\n"
            "  instanciavel: true\n"
            "  fechada: true\n"
            "  versao: 01900000-0000-7000-8000-000000000011\n"
            "  fichas: 6\n"
        ),
    }


def _lista_de_tarefas_contratual(classe: str, itens: list[dict[str, Any]]) -> dict[str, Any]:
    """A lista de uma página só, na forma que `tarefas listar --json` devolve."""
    return {
        "classe": classe,
        "itens": itens,
        "total": len(itens),
        "parcial": False,
        "cursor": None,
        "avisos": [],
        "proximo": None,
    }


def _envelope_raro_hub(
    verbo: str,
    ato: str,
    *,
    estado: str,
    tema: str,
    vista_principal: str,
) -> tuple[int, dict[str, Any]]:
    # Quando o alvo sob inspeção é a própria moldura (`tela:hub`) no estado `erro`,
    # a casca recebe erro 503 nas suas rotas para renderizar a degradação declarada.
    if vista_principal == "hub" and estado == "erro":
        return _envelope_erro_servico("porta das telas indisponível no estado erro (envelope contratual)")
    if verbo == "preferencia" and ato == "ler":
        return _envelope_ok({"preferencia": "tema", "valor": tema})
    if verbo == "ops" and ato == "listar":
        return _envelope_ok(
            {
                "telas": [
                    {"id": "casa", "rotulo": "Casa", "href": "/", "posicao": 1, "face": "casa"},
                    {"id": "lousa", "rotulo": "Lousa", "href": "/lousa/", "posicao": 2, "face": "lousa"},
                ]
            }
        )
    if verbo == "tarefas" and ato == "listar":
        return _envelope_ok({**_lista_de_tarefas_contratual("espera-dono", []), "orfaos": 0})
    return _envelope_erro_servico(f"ato '{verbo} {ato}' sem envelope contratual na vista hub")


def _lista_de_desenhos_contratual(*, vazia: bool) -> dict[str, Any]:
    itens = [] if vazia else [
        {
            "chave": f"desenho:{UUID_DIAGRAMA_CONTRATUAL}",
            "rotulo": "A tela lê pela porta",
            "tipo": "diagrama",
            "formato": "drawio",
            "versao": "1",
            "gravado_em": "2026-12-20T14:45:00+00:00",
        },
        {
            "chave": f"desenho:{UUID_FIGURA_CONTRATUAL}",
            "rotulo": "Renderização local somente leitura",
            "tipo": "diagrama",
            "formato": "html",
            "versao": "1",
            "gravado_em": "2026-12-19T18:10:00+00:00",
        },
    ]
    return {"classe": "desenho", "total": len(itens), "itens": itens, "parcial": False}


def _envelope_raro_lousa(
    verbo: str,
    ato: str,
    *,
    estado: str,
) -> tuple[int, dict[str, Any]]:
    if estado == "erro":
        return _envelope_erro_servico("serviço de leitura indisponível (envelope contratual de erro)")
    if verbo == "persona" and ato == "listar":
        return _envelope_ok(
            {
                "cadeiras": [
                    {
                        "slug": "engenharia",
                        "rotulo": "Engenharia",
                        "apelido": "Gabriel Chimpanzé",
                    },
                    {
                        "slug": "design",
                        "rotulo": "Design",
                        "apelido": "Marina",
                    },
                ]
            }
        )
    if verbo == "fila" and ato == "status":
        pendentes = 0 if estado == "vazio" else 1
        return _envelope_ok(
            [
                {
                    "persona": "engenharia",
                    "pendentes": pendentes,
                    "penduradas": 0,
                    "estado": "vazia" if pendentes == 0 else "pendente",
                }
            ]
        )
    if verbo == "fila" and ato == "ler":
        if estado == "vazio":
            return _envelope_ok([])
        return _envelope_ok(
            [
                {
                    "msgid": "20261220T144500-design",
                    "de": "design",
                    "tipo": "pedido",
                    "assunto": "Conferir a aba Cartas",
                    "corpo": "Leitura anterior da caixa preservada para inspeção do estado da região.",
                    "ref": "card:5201",
                    "pede_acao": True,
                }
            ]
        )
    if verbo == "sessao" and ato == "listar":
        if estado == "vazio":
            return _envelope_ok({"sessoes": []})
        return _envelope_ok({"sessoes": [{"cadeira": "engenharia", "ativa": True}]})
    if verbo == "tarefas" and ato == "listar":
        titulos = (
            []
            if estado == "vazio"
            else [{"chave": "2026.5201", "titulo": "Conferir a renderização local das telas"}]
        )
        return _envelope_ok(_lista_de_tarefas_contratual("card", titulos))
    if verbo == "expediente" and ato == "ler":
        if estado == "vazio":
            return _envelope_ok([])
        return _envelope_ok(
            [
                {
                    "chave": "card:5201",
                    "card": "5201",
                    "situacao": "em_curso",
                    "estagio": "capturando",
                    "chapeu": "back-end",
                    "proxima_jogada": "Conferir renderização local somente leitura no estado anterior",
                    "criterio_fecho": "Faixa de dado antigo visível acima do conteúdo preservado",
                    "atualizado_em": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00-03:00",
                    "versao": 1,
                    "blocos": [
                        {
                            "tipo": "paragrafo",
                            "texto": "Leitura anterior da lousa preservada para inspeção do estado da região.",
                        }
                    ],
                }
            ]
        )
    if verbo == "busca" and ato == "listar":
        return _envelope_ok(_lista_de_desenhos_contratual(vazia=estado == "vazio"))
    return _envelope_erro_servico(f"ato '{verbo} {ato}' sem envelope contratual na vista lousa")


def _envelope_raro_casa(
    verbo: str,
    ato: str,
    args: Sequence[str],
    *,
    estado: str,
) -> tuple[int, dict[str, Any]]:
    if estado == "erro":
        return _envelope_erro_servico("fichário indisponível (envelope contratual de erro)")
    vazio = estado == "vazio"
    if verbo == "tarefas" and ato == "listar":
        return _envelope_ok(_lista_de_tarefas_contratual("insumo", []))
    if verbo == "preferencia" and ato == "ler":
        if vazio:
            return _envelope_ok(
                {"preferencia": "vistas", "valor": None, "motivo": "sem preferência gravada", "versao": "nenhuma"}
            )
        vista_salva = {
            "id": "telas-do-hub",
            "nome": "Telas do hub",
            "pergunta": "Que telas o hub da casa serve?",
            "icone": "lista",
            "endereco": "/fichas/tela",
        }
        return _envelope_ok(
            {
                "preferencia": "vistas",
                "valor": [vista_salva],
                "motivo": None,
                "versao": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00+00:00",
            }
        )
    if verbo == "busca" and ato == "ler":
        alvo = _extrair_subcomando_posicional(args) or ""
        if alvo == "shape:shape":
            return _envelope_ok(_catalogo_yaml_contratual(vazio=vazio))
        slug = alvo.split(":", 1)[-1] if ":" in alvo else "tela"
        if vazio:
            return _envelope_ok({"yaml": f"classe: {slug}\nfichas: []\n"})
        return _envelope_ok(
            {
                "yaml": (
                    f"classe: {slug}\n"
                    "fichas:\n"
                    f"- chave: {slug}:lousa\n"
                    "  rotulo: Lousa\n"
                    "  situacao: ativa\n"
                )
            }
        )
    if verbo == "busca" and ato == "consultar":
        if vazio:
            return _envelope_ok({"fichas": [], "total": 0})
        return _envelope_ok(
            {
                "fichas": [{"chave": "tela:lousa", "rotulo": "Lousa", "classe": "tela"}],
                "total": 1,
            }
        )
    return _envelope_erro_servico(f"ato '{verbo} {ato}' sem envelope contratual na vista casa")


def _svg_diagrama_contratual() -> str:
    # As cores vêm em par, claro e escuro, na forma que o draw.io exporta com o tema automático.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="100" viewBox="0 0 400 100" '
        f'style="color-scheme: light dark;" content="{html.escape(_DIAGRAMA_CONTRATUAL)}">'
        '<style type="text/css">rect, path { stroke: light-dark(#000000, #ffffff); } '
        'text { fill: light-dark(#000000, #ffffff); }</style>'
        '<g fill="none"><rect x="20" y="20" width="120" height="60"/>'
        '<rect x="260" y="20" width="120" height="60"/><path d="M140 50H260"/></g>'
        '<g text-anchor="middle"><text x="80" y="55">Tela</text><text x="320" y="55">Porta</text>'
        '<text x="200" y="42">lê</text></g></svg>'
    )


def _envelope_raro_figuras(
    verbo: str,
    ato: str,
    args: Sequence[str],
    *,
    estado: str,
) -> tuple[int, dict[str, Any]]:
    if estado == "erro":
        return _envelope_erro_servico("serviço de figuras indisponível (envelope contratual de erro)")
    if verbo == "busca" and ato == "ler":
        alvo = _extrair_subcomando_posicional(args) or ""
        em_drawio = alvo.startswith(f"desenho:{UUID_DIAGRAMA_CONTRATUAL}")
        ident = UUID_DIAGRAMA_CONTRATUAL if em_drawio else UUID_FIGURA_CONTRATUAL
        desenho = {
            "id": ident,
            "tipo": "diagrama",
            "versao": 1,
            "formato": "html",
            "data_desenho": "2026-12-20",
            "titulo": "Renderização local somente leitura",
            "pergunta": "Como o julgador visual isola as telas em loopback?",
            "frase_leitura": "O navegador acessa apenas 127.0.0.1 sob contratos de leitura.",
            "ficha": "componente:verificador",
            "conteudo": _html_figura_contratual(),
        }
        if em_drawio:
            desenho |= {
                "formato": "drawio",
                "conteudo": _DIAGRAMA_CONTRATUAL,
                "ligacoes": [
                    {"origem": "Tela", "destino": "Porta", "rotulo": "lê", "pagina": "Leitura", "solta": False}
                ],
            }
        so_imagem = em_drawio and alvo.endswith("!imagem")
        return _envelope_ok(
            {
                "chave": f"desenho:{ident}{'!imagem' if so_imagem else ''}",
                "chave_canonica": f"desenho:{ident}",
                "classe": "desenho",
                "morada": "banco",
                "versao": "1",
                "conteudo": (
                    _svg_diagrama_contratual() if so_imagem else json.dumps(desenho, ensure_ascii=False)
                ),
            }
        )
    return _envelope_erro_servico(f"ato '{verbo} {ato}' sem envelope contratual na vista figuras")


class ClienteVistasLeitura:
    """Adaptador `EnviarPortaFn` somente leitura para o servidor das telas em loopback."""

    def __init__(
        self,
        *,
        vista_principal: str,
        sujeito: str,
        estado: str,
        tema: str = "claro",
        release_raiz: Path,
        env: Mapping[str, str],
        deadline: float,
        caminho_vistas: Path | None = None,
    ) -> None:
        self._sujeito = exigir_sujeito_visual(
            {"PF_SUJEITO": sujeito},
            recebido=f"tela:{vista_principal}",
        )
        self._vista_principal = vista_principal.strip()
        self._estado = estado.strip() or "cheio"
        self._tema = tema.strip() or "claro"
        self._release_raiz = Path(release_raiz)
        self._env = dict(env)
        self._deadline = float(deadline)
        self._caminho_vistas = resolver_caminho_vistas_canal(
            release_raiz=self._release_raiz,
            env=self._env,
            caminho_override=caminho_vistas,
        )
        self._vistas = carregar_vistas_canal(self._caminho_vistas)
        validar_envelopes_contra_vistas(self._vistas, vista_alvo=self._vista_principal)
        self._lock = threading.Lock()
        self._atos_lidos: list[RegistroAtoLido] = []
        self._violacoes: list[ViolacaoVista] = []
        self._erro_fatal: Recusa | None = None

    @property
    def sujeito(self) -> str:
        return self._sujeito

    @property
    def vistas(self) -> Mapping[str, Mapping[str, Any]]:
        return self._vistas

    def definir_estado(self, novo_estado: str) -> None:
        with self._lock:
            self._estado = novo_estado.strip() or "cheio"

    def definir_tema(self, novo_tema: str) -> None:
        with self._lock:
            self._tema = novo_tema.strip() or "claro"

    def obter_violacoes(self) -> tuple[ViolacaoVista, ...]:
        with self._lock:
            return tuple(self._violacoes)

    def obter_atos_lidos(self) -> tuple[RegistroAtoLido, ...]:
        with self._lock:
            return tuple(self._atos_lidos)

    def verificar_erro_fatal(self) -> None:
        with self._lock:
            erro = self._erro_fatal
        if erro is not None:
            raise erro

    def resumo_trilha(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sujeito": self._sujeito,
                "vistas_canal": str(self._caminho_vistas),
                "atos_lidos": [a.como_dict() for a in self._atos_lidos],
                "violacoes_vistas": [v.como_dict() for v in self._violacoes],
            }

    def _registrar_violacao(
        self,
        vista: str,
        verbo: str,
        ato: str,
        args: Sequence[str],
        motivo: str,
    ) -> None:
        with self._lock:
            self._violacoes.append(
                ViolacaoVista(
                    vista=vista,
                    verbo=verbo,
                    ato=ato,
                    args=tuple(str(a) for a in args),
                    motivo=motivo,
                )
            )

    def _registrar_leitura(self, reg: RegistroAtoLido) -> None:
        with self._lock:
            self._atos_lidos.append(reg)

    def _registrar_erro_fatal(self, recusa: Recusa) -> None:
        with self._lock:
            if self._erro_fatal is None:
                self._erro_fatal = recusa

    def _prazo_restante_s(self, referencia: str) -> float:
        restante = self._deadline - time.monotonic()
        if restante <= 0.0:
            recusa = _recusa_vistas(
                referencia,
                "prazo monotônico esgotado durante a leitura de vistas da tela",
                saida=5,
                codigo="tempo-esgotado",
            )
            self._registrar_erro_fatal(recusa)
            raise recusa
        return restante

    def _montar_env_verbo(self) -> dict[str, str]:
        amb = dict(self._env)
        for chave in _ENV_CLAVE_REMOVIDAS:
            amb.pop(chave, None)
        amb["PF_SUJEITO"] = self._sujeito
        amb["PLATAFIRMA_SUJEITO"] = self._sujeito
        return amb

    def _executar_verbo_real(
        self,
        vista: str,
        verbo: str,
        ato: str,
        args: tuple[str, ...],
    ) -> tuple[int, dict[str, Any]]:
        binario = _resolver_binario_verbo(
            verbo,
            release_raiz=self._release_raiz,
            env=self._env,
        )
        if binario is None:
            recusa = _recusa_vistas(
                verbo,
                f"binário do verbo '{verbo}' ausente para leitura do estado cheio da vista '{vista}'",
            )
            self._registrar_erro_fatal(recusa)
            return 503, {"erro": recusa.cura}

        timeout_s = self._prazo_restante_s(f"{verbo} {ato}")
        cmd = [str(binario), ato, *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=self._montar_env_verbo(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            recusa = _recusa_vistas(
                f"{verbo} {ato}",
                f"verbo '{verbo} {ato}' excedeu o prazo no estado cheio",
                saida=5,
                codigo="tempo-esgotado",
            )
            self._registrar_erro_fatal(recusa)
            return 504, {"erro": recusa.cura}
        except OSError as exc:
            recusa = _recusa_vistas(
                f"{verbo} {ato}",
                f"falha ao executar '{verbo} {ato}' no estado cheio: {exc}",
            )
            self._registrar_erro_fatal(recusa)
            return 503, {"erro": recusa.cura}

        if proc.returncode in (3, 5):
            # Em `preferencia ler tema`, saída 3 indica preferência ainda não gravada (cai no tema do recorte).
            if verbo == "preferencia" and ato == "ler" and args[:1] == ("tema",) and proc.returncode == 3:
                resp_tema = _envelope_ok({"preferencia": "tema", "valor": self._tema})
                self._registrar_leitura(
                    RegistroAtoLido(
                        vista=vista,
                        verbo=verbo,
                        ato=ato,
                        args=args,
                        estado="cheio",
                        modo="real",
                        exit_code=0,
                        status_http=200,
                    )
                )
                return resp_tema
            saida_rec = 5 if proc.returncode == 5 else 3
            cod_rec = "tempo-esgotado" if saida_rec == 5 else "dependencia-sem-resposta"
            detalhe = (proc.stderr or proc.stdout or "").strip()[:240]
            recusa = _recusa_vistas(
                f"{verbo} {ato}",
                f"verbo de leitura '{verbo} {ato}' falhou na saída {proc.returncode}: {detalhe or 'sem detalhe'}",
                saida=saida_rec,
                codigo=cod_rec,
            )
            self._registrar_erro_fatal(recusa)
            return 503, {"erro": recusa.cura}

        self._registrar_leitura(
            RegistroAtoLido(
                vista=vista,
                verbo=verbo,
                ato=ato,
                args=args,
                estado="cheio",
                modo="real",
                exit_code=int(proc.returncode),
                status_http=200,
            )
        )
        return (
            200,
            {
                "exit_code": int(proc.returncode),
                "stdout": {"texto": proc.stdout},
                "stderr": {"texto": proc.stderr},
            },
        )

    def _executar_envelope_raro(
        self,
        vista: str,
        verbo: str,
        ato: str,
        args: tuple[str, ...],
        *,
        estado: str,
        tema: str,
    ) -> tuple[int, dict[str, Any]]:
        if vista == "hub":
            st, resp = _envelope_raro_hub(
                verbo, ato, estado=estado, tema=tema, vista_principal=self._vista_principal
            )
        elif vista == "lousa":
            st, resp = _envelope_raro_lousa(verbo, ato, estado=estado)
        elif vista == "casa":
            st, resp = _envelope_raro_casa(verbo, ato, args, estado=estado)
        elif vista == "figuras":
            st, resp = _envelope_raro_figuras(verbo, ato, args, estado=estado)
        else:
            st, resp = _envelope_erro_servico(f"vista '{vista}' sem envelope contratual")
        self._registrar_leitura(
            RegistroAtoLido(
                vista=vista,
                verbo=verbo,
                ato=ato,
                args=args,
                estado=estado,
                modo="envelope",
                exit_code=int(resp.get("exit_code", 0 if st == 200 else 3)),
                status_http=st,
            )
        )
        return st, resp

    async def _despachar_item(
        self,
        vista: str,
        item: Mapping[str, Any],
        *,
        estado: str,
        tema: str,
    ) -> tuple[int, dict[str, Any]]:
        verbo = str(item.get("verbo") or "").strip().lower()
        ato = str(item.get("ato") or "").strip().lower()
        args_raw = item.get("args")
        args = (
            tuple(str(a) for a in args_raw)
            if isinstance(args_raw, Sequence) and not isinstance(args_raw, (str, bytes))
            else ()
        )
        turno_texto = str(item.get("turno_texto") or "")
        stdin = item.get("stdin") if isinstance(item.get("stdin"), str) else None
        ok, motivo = validar_ato_somente_leitura(
            self._vistas,
            vista,
            verbo,
            ato,
            args,
            turno_texto=turno_texto,
            stdin=stdin,
        )
        if not ok:
            self._registrar_violacao(vista, verbo, ato, args, motivo)
            return 403, {"recusado": True, "erro": motivo}

        # No estado cheio, `preferencia ler tema` devolve o tema do recorte em inspeção
        # para não conflitar com a preferência pessoal gravada do sujeito.
        if estado == "cheio" and vista == "hub" and verbo == "preferencia" and ato == "ler":
            st, resp = _envelope_ok({"preferencia": "tema", "valor": tema})
            self._registrar_leitura(
                RegistroAtoLido(
                    vista=vista,
                    verbo=verbo,
                    ato=ato,
                    args=args,
                    estado="cheio",
                    modo="real",
                    exit_code=0,
                    status_http=st,
                )
            )
            return st, resp

        # O diagrama de exemplo não está no banco: responde por envelope também no estado cheio.
        eh_diagrama_de_exemplo = vista == "figuras" and any(
            arg.startswith(f"desenho:{UUID_DIAGRAMA_CONTRATUAL}") for arg in args
        )
        if estado == "cheio" and not eh_diagrama_de_exemplo:
            import anyio

            return await anyio.to_thread.run_sync(
                self._executar_verbo_real,
                vista,
                verbo,
                ato,
                args,
            )
        return self._executar_envelope_raro(
            vista,
            verbo,
            ato,
            args,
            estado=estado,
            tema=tema,
        )

    async def enviar(self, token: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Interface `EnviarPortaFn` injetada em `ClientePortaDasTelas`."""
        del token
        with self._lock:
            estado = self._estado
            tema = self._tema

        vista = str(payload.get("vista") or "").strip()
        if not vista or vista not in self._vistas:
            motivo = f"vista '{vista}' fora de vistas-canal.json"
            self._registrar_violacao(vista, "", "", (), motivo)
            return 403, {"recusado": True, "erro": motivo}

        lote = payload.get("lote")
        if lote is not None:
            if not isinstance(lote, list):
                motivo = "campo 'lote' precisa ser lista"
                self._registrar_violacao(vista, "", "lote", (), motivo)
                return 400, {"erro": motivo}
            if len(lote) > TETO_LOTE_VISTAS:
                motivo = f"lote com {len(lote)} itens acima do teto de {TETO_LOTE_VISTAS}"
                self._registrar_violacao(vista, "", "lote", (), motivo)
                return 400, {"erro": motivo}
            resultados: list[dict[str, Any]] = []
            for entry in lote:
                if not isinstance(entry, Mapping):
                    motivo = "item inválido em lote de leitura"
                    self._registrar_violacao(vista, "", "lote", (), motivo)
                    return 400, {"erro": motivo}
                st_item, resp_item = await self._despachar_item(
                    vista,
                    entry,
                    estado=estado,
                    tema=tema,
                )
                if st_item == 403:
                    return 403, resp_item
                if st_item != 200:
                    return st_item, resp_item
                resultados.append(resp_item)
            return 200, {"lote": resultados}

        return await self._despachar_item(vista, payload, estado=estado, tema=tema)
