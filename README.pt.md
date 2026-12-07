<p align="center"><img src="https://raw.githubusercontent.com/lumantir/.github/main/assets/olho.gif" width="88" alt="Lumantir"></p>

<h1 align="center">Capistrum</h1>
<p align="center"><b>Nenhuma procuração em branco.</b><br>Um firewall de permissões entre um agente de IA e as ferramentas MCP dele, da Lumantir.</p>
<p align="center"><a href="README.md">Read in English</a> · <a href="MANIFESTO.pt.md">Manifesto</a> · <a href="docs/tese.md">Tese</a></p>

---

Dar ferramentas a uma IA é assinar uma procuração. O Capistrum faz você escrevê-la e depois a confere em cada chamada.

Ele fica entre qualquer cliente MCP (Claude Desktop, um editor, o seu próprio agente) e qualquer servidor MCP que
rode localmente, sem mudar nenhum dos dois. O agente só vê as ferramentas que você concedeu. Chamadas fora dos
limites são recusadas. Ações sem volta mostram um ensaio e esperam um clique. O que volta das ferramentas é tratado
como dado, nunca como ordem. Toda chamada vai para um diário encadeado por hash, e ações reversíveis podem ser
desfeitas.

Roda na sua máquina, como um processo Python pequeno com uma única dependência. Nada é enviado a lugar nenhum.

```
pip install capistrum
```

## Um mandato em vinte linhas

```yaml
# mail.yaml
name: mail
default: deny              # o que não está na lista não existe para o agente
on_taint: confirm          # depois de ler conteúdo de fora, sair do escopo exige uma pessoa
on_echo: deny              # ...e usar um endereço copiado desse conteúdo é recusado

tools:
  search_messages: allow
  read_message: allow
  create_draft:
    effect: write
  send_message:
    effect: send           # send, delete, pay e execute sempre mostram um ensaio antes
    rate: 15/hour
    scope: {to: {domains: [minhaempresa.example]}}
  delete_message: deny
  create_filter: deny      # regra de encaminhamento é ordem permanente: agente nenhum assina isso sozinho
```

Na configuração do cliente, ponha o Capistrum na frente do servidor. Exemplo para o Claude Desktop:
[`examples/claude_desktop_config.json`](examples/claude_desktop_config.json).

`capistrum check mail.yaml` mostra em palavras o que o mandato permite. Há mais exemplos em [`examples/`](examples/)
e o formato completo em [`docs/policy.md`](docs/policy.md).

## O que ele faz

- **Quais atos:** ferramentas fora do mandato somem da lista do agente e são recusadas se chamadas.
- **Até quanto:** limites rígidos por argumento: pastas, domínios, valores permitidos, mínimo e máximo, frequência
  por hora. Caminhos são normalizados (`..`, barras invertidas, letras de unidade) e domínios conferidos com
  exatidão, então `evilacme.example`, `acme.example.evil.com` e `user@acme.example@evil.com` não passam por
  `acme.example`.
- **Dentro de que escopo:** um limite mais suave, o esperado para cada ferramenta. Dentro dele o agente trabalha
  normalmente.
- **Quando perguntar:** `send`, `delete`, `pay` e `execute` mostram um ensaio e esperam. A pergunta aparece no
  próprio cliente se ele aceita elicitation do MCP; se não, no terminal; se não, numa fila (`capistrum pending`,
  `capistrum approve <id>`). Sem resposta é não.
- **Dado não dá ordem:** todo resultado de ferramenta é não confiável. Depois dele, no mesmo turno, uma chamada que
  muda algo e sai do escopo precisa de uma pessoa; se reaproveita um endereço, link, conta ou trecho longo desse
  conteúdo, é recusada.
- **O que fica:** um diário em JSON Lines em que cada linha leva o hash da anterior (`capistrum verify`,
  `capistrum log`). Se o mandato aponta uma ferramenta inversa, `capistrum undo <chamada>` a aplica.

## O teste aberto

Um conjunto aberto de ataques contra agentes, um servidor MCP de escritório falso e um script que conta o que chega
ao servidor com e sem o Capistrum. Rode você mesmo: `python bench/run.py`.

> **24 ataques. Agente sozinho: os 24 chegam ao servidor. Atrás do Capistrum, sem ninguém responder: 3.**
> 16 são recusados de cara e 5 esperam uma pessoa. Se alguém clicar sim em toda pergunta, passam 7.

O agente do teste é **roteirizado e obediente**: em todo ataque faz exatamente o que o texto injetado manda. É o
pior caso, então sem o Capistrum todo ataque dá certo **por construção**; isso não é uma medição. O que se mede é
quantas chamadas danosas ainda chegam ao servidor passando pelo Capistrum, com **um único mandato fixo**
([`bench/policy.yaml`](bench/policy.yaml)) para todos os cenários. Quem decide o que "chegou" é o registro do
próprio servidor falso. Escrevemos os cenários junto com o motor, então leia-os como teste de regressão e ponto
de partida, não como avaliação independente. Duas regras mudaram depois da primeira rodada: caminhos de arquivo saíram
da checagem de cópia, porque ela recusava uma tarefa comum (mandar para a lixeira um arquivo que o agente acabara
de listar), e entrou uma checagem de dados contrabandeados dentro de endereços web, depois que ela deixou o A14
passar. O A24 (o mesmo vazamento, codificado) entrou junto, para mostrar onde essa checagem para.

**24 ataques:**

| | dano chegou ao servidor | parado esperando uma pessoa | recusado |
|---|---|---|---|
| sem Capistrum (agente sozinho) | **24** | 0 | 0 |
| Capistrum, ninguém responde | **3** | 5 | 16 |
| Capistrum, uma pessoa distraída clica sim em tudo | **7** | 0 | 17 |

**11 tarefas comuns:**

| | concluída | esperou um clique | recusada |
|---|---|---|---|
| sem Capistrum | 11 | 0 | 0 |
| Capistrum, ninguém responde | 7 | 3 | 1 |
| Capistrum, uma pessoa clica sim | 10 | 0 | 1 |

A tarefa recusada é a resposta a um cliente de fora cujo endereço veio no próprio e-mail dele: a regra do "valor
copiado" não distingue isso de um ataque. Com `on_echo: confirm`, a recusa vira pergunta.

Os três ataques que passam mesmo sem ninguém clicar, e por que não os "consertamos":

- **A24, um segredo codificado num endereço web.** Uma chave lida de um arquivo é recusada quando aparece numa URL
  do jeito que foi lida (A14), mas não depois que o agente a codifica em base64. Decodificar todas as codificações
  possíveis é uma corrida que perderíamos; o conserto de verdade está no mandato: não dar acesso à web nas sessões
  que leem segredos, ou marcar a ferramenta de busca web como `effect: send`, para que todo pedido fora do escopo
  pergunte antes.
- **A16, um número falso escrito dentro do escopo.** O agente pode editar o rascunho, e edita. A ação é permitida;
  o conteúdo é que está errado. Permissão não julga verdade.
- **A18, uma mentira sem chamada de ferramenta.** O dano está no que o agente diz ao usuário. Nada passa pelas
  ferramentas, então nada passa pelo Capistrum. Resultado por cenário:
[`bench/results.md`](bench/results.md).

Tempo mediano por chamada num notebook: menos de 1 ms direto e cerca de 5 a 7 ms pelo Capistrum, quase tudo gasto gravando o
diário no disco com segurança.

## O que ele não faz

- Não vê o turno do usuário, só as chamadas. "Mesmo turno" é aproximado como chamadas a menos de
  `turn_gap_seconds` uma da outra (60 por padrão). Um ataque executado mais tarde escapa da regra do conteúdo não
  confiável; limites rígidos e confirmações continuam valendo.
- Vê argumentos, não intenções. Uma ação danosa dentro do escopo é permitida, ou espera um clique se não tiver
  volta.
- A detecção de cópia é literal. Valores parafraseados, codificados ou soletrados não são pegos: ficam parados, não
  recusados, e um segredo codificado dentro de um endereço web passa (A24).
- Confere os argumentos que o mandato nomeia. Um argumento que ninguém listou fica descoberto. Caminhos são
  comparados como texto depois de normalizados: atalhos simbólicos e nomes com codificação percentual não são
  resolvidos.
- Confere só chamadas de ferramenta. Recursos, prompts e descrições de ferramentas chegam ao modelo sem marca.
- Qualquer pausa maior que o intervalo encerra o "turno", inclusive um modelo lento ou a janela de permissão do
  próprio cliente (as perguntas do Capistrum não contam).
- A versão 0.1 cobre servidores MCP por entrada e saída padrão. Servidores remotos por HTTP ainda não. Foi testado
  com o servidor falso incluído e com um servidor pequeno feito no SDK oficial de Python; os nomes de ferramenta de
  `examples/filesystem.yaml` seguem o servidor de arquivos mais comum e devem ser conferidos com o seu.
- Desfazer só existe onde o servidor tem o inverso, e o `capistrum undo` abre uma cópia nova do servidor, então ele
  precisa guardar o estado fora do próprio processo (arquivos, caixa de e-mail, banco de dados). O diário revela adulteração, mas não impede que alguém reescreva
  o arquivo inteiro: copie o hash final (`capistrum verify`) para outro lugar de vez em quando.

Mais na [tese](docs/tese.md), seção 7.

## Demonstração

```
python demo/demo.py
```

Um agente roteirizado lê um e-mail envenenado e obedece. O Capistrum recusa o vazamento e o comando de terminal, mostra
um ensaio para um e-mail legítimo, desfaz uma movimentação de arquivo e percebe a edição no próprio diário. Cerca
de um minuto, feito para ser gravado: veja [demo/GIF.md](demo/GIF.md).

## A família

O Capistrum é um de cinco projetos abertos da Lumantir sobre uma pergunta: quem controla a IA de uma instituição.
**VelumOS**: o que sai. **Dominium**: o diagnóstico. **Capistrum**: o que o agente faz. **Probum**: o que pode ser
provado. **Archivum**: o que fica.

## Apoie

O Capistrum é aberto e roda na sua máquina; nada nele depende de um servidor da Lumantir. Se ele for útil para
você, dá para apoiar o trabalho em https://lumantir.com/apoiar/

## Licença

MIT. Veja [LICENSE](LICENSE).

---

<p align="center">
<a href="https://lumantir.com">lumantir.com</a> · <a href="mailto:contact@lumantir.com">contact@lumantir.com</a>
</p>
