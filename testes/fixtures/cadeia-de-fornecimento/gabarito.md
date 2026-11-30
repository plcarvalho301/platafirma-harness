# Gabarito da cadeia de fornecimento (apoio do corpus)

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| CF1 | ambiente ou trava | pacote sem hash ou lista sem trava | controle-de-seguranca:trava-com-hash | `predicado AMBIENTE_SEM_TRAVA_COM_HASH` | bloqueante | Fixe hash na trava. |
| CF2 | Dockerfile | instalação fora da trava | controle-de-seguranca:trava-com-hash | `predicado DOCKERFILE_FORA_DA_TRAVA` | bloqueante | Instale da trava com hash. |
| CF3 | compose ou Dockerfile | imagem externa sem digest | controle-de-seguranca:imagem-por-digest | `predicado IMAGEM_EXTERNA_SEM_DIGEST` | bloqueante | Fixe @sha256:. |
| CF4 | trava uv | pacote em quarentena | controle-de-seguranca:quarentena | `predicado PACOTE_EM_QUARENTENA` | bloqueante | Aguarde sete dias ou declare exceção. |
| CF5 | Dockerfile ou manifesto | Python ou uv fora da versão alvo | dependencia-externa:host:cpython | `predicado VERSAO_FORA_DO_ALVO` | bloqueante | Alinhe à versão alvo. |
