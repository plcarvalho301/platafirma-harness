# controle

Pasta do harness com o plano de controle: o agregador roda os verbos em laço e grava um JSON de
estado; a tela (`/`, `/cadeira/<slug>`, `/feito`) só lê esse arquivo. A tela é o contêiner da stack
`harness-controle`; o agregador é a unit `harness-agregador` (`systemd --user`) no host.

Por que existe: plano de controle do harness com agregador de estado e tela de leitura.

## Como sobe

Pré-requisitos: as redes externas `plataforma-wiki_default` e `motor_malha` de pé (stacks de
conhecimento e do motor). O motor de front (Taipa) não entra nesta imagem: o painel carrega folha,
script, fontes e ícones do serviço único em `/taipa/` (`stack:taipa`).

```
ops promover arvore-da-release release:platafirma-harness:<sha>
/opt/platafirma/current/harness/deploy-harness/instalar
```

A promoção da família `platafirma-harness` converge a stack `harness-controle` e reinicia a unit
`harness-agregador.service` quando ela já está instalada. Em host novo ou após mudança na unit
(`controle/systemd/harness-agregador.service`), `instalar` liga e inicia o agregador. Para convergir
apenas a stack sem nova promoção, use `ops subir instancia stack:harness-controle`; para reiniciar
manualmente o agregador, use `ops reiniciar harness-agregador`.

Subiu quando `ops listar instancia` mostra `harness-controle-tela-1` «Up» em `127.0.0.1:8091` e
`ops listar instancia harness-agregador` mostra a unit ativa (`Active: active (running)`). A tela
sem o agregador sobe, mas pinta todo bloco como indisponível.

Armadilha: se o arquivo da unit mudou no disco sem `daemon-reload`, o reinício avisa «changed on
disk» e pede nova execução de `instalar` (ou `systemctl --user daemon-reload`) antes de reiniciar.
