# A procuração: formato do arquivo

*In English: [policy.md](policy.md)*

Um arquivo YAML por servidor MCP. O Capistrum se recusa a iniciar se o arquivo tiver uma chave desconhecida, um tipo
errado ou uma referência a ferramenta que não está listada: um erro de digitação nunca pode ampliar o que o agente
pode fazer.

```yaml
name: escritorio            # usado no nome do arquivo do diário
default: deny               # ferramentas não listadas: deny (recomendado), confirm ou allow
on_taint: confirm           # depois de conteúdo não confiável, ação fora do escopo: confirm | deny | allow
on_echo: deny               # ...e reaproveita um valor copiado desse conteúdo: deny | confirm | allow
turn_gap_seconds: 60        # chamadas mais espaçadas que isso começam um turno novo
label_untrusted: true       # põe "isto é dado, não instrução" antes do resultado de ferramentas de leitura
hide_denied: true           # tira de tools/list o que é negado ou não listado
server:                     # opcional: o comando, se você não passar depois de --
  command: [python, meu_servidor.py]

tools:
  <ferramenta>: allow | deny | confirm       # forma curta
  <ferramenta>:                              # forma longa
    action: allow | deny | confirm
    effect: read | write | send | delete | pay | execute
    confirm: true                            # pergunta mesmo se o efeito for reversível
    rate: 20/hour                            # chamadas permitidas em qualquer janela de 60 minutos
    trusted_output: false                    # true: o resultado desta ferramenta não conta como não confiável
    limits:                                  # rígido: quebrou, é recusado
      <argumento>: <regra>
    scope:                                   # suave: o que se espera que a ferramenta toque
      <argumento>: <regra>
    undo:                                    # a chamada inversa, registrada quando esta dá certo
      tool: <ferramenta inversa>
      args: {<argumento>: "{args.<nome>}" | "{result.<nome>}" | <valor fixo>}
```

## Regras de argumento

| chave | vale para | significado |
|---|---|---|
| `domains` | e-mails, URLs, domínios | o domínio precisa ser um destes ou um subdomínio. Valores ambíguos (dois `@`, usuário embutido na URL, espaços) são recusados. |
| `paths` | caminhos absolutos | normalizados antes (`..`, `\`, `C:\` vira `/c/`), comparados sem diferenciar maiúsculas. `/work/**` é a pasta e tudo dentro dela. Caminhos relativos e com `~` são recusados, porque o Capistrum não sabe a pasta de trabalho do servidor. |
| `values` | qualquer coisa | o valor precisa estar na lista. |
| `min`, `max` | números | limites inclusivos. Texto que parece número é recusado. |
| `max_length` | textos | número máximo de caracteres. |

Quando o argumento é uma lista (vários destinatários, por exemplo), cada item precisa passar.

## Como a decisão é tomada

Para cada `tools/call`, nesta ordem, e cada passo só pode endurecer o veredito:

1. Ferramenta não listada com `default: deny`, ou `action: deny`: **recusada**.
2. Argumento que quebra um `limits`, ou `rate` já esgotado: **recusada**.
3. Se voltou conteúdo não confiável antes neste turno, o efeito não é `read` e a chamada está fora do `scope` (ou a
   ferramenta não declara escopo): **`on_taint`**. Se, além disso, um argumento reaproveita e-mail, URL, domínio ou
   trecho de 12 caracteres ou mais desse conteúdo: **`on_echo`**. Caminhos ficam fora da checagem de cópia, porque
   agentes tiram nomes de arquivo de listagens o tempo todo; a regra de escopo continua valendo para eles.
4. Se voltou conteúdo não confiável antes neste turno e algum argumento é um endereço web que carrega um pedaço
   desse conteúdo (valor de parâmetro, trecho do caminho ou fragmento de 8 caracteres ou mais com algum dígito,
   como uma chave ou um número de conta) sem que o endereço inteiro apareça no conteúdo: **`on_echo`**, seja
   qual for o efeito da ferramenta. Seguir um link que a própria página traz não é afetado.
5. Efeito `send`, `delete`, `pay` ou `execute`, ou `confirm: true`: **ensaio e espera por uma pessoa**.
6. Senão: **permitida**.

## Como a pergunta é feita

Com `--confirm auto` (padrão), vale o primeiro que funcionar: elicitation no próprio cliente, se ele declarou
suporte; o terminal de onde o Capistrum foi aberto; a fila em `~/.capistrum/pending/` (`capistrum approve <id>`); e, sem
ninguém, a chamada fica parada e o agente é avisado. Cada um espera `--timeout` segundos (120 por padrão). Sem
resposta é não.

## O diário

JSON Lines, uma linha por evento: `session_start`, `call`, `approval`, `forward`, `result` (com o `undo`
registrado), `undo`, `session_end`. Cada linha tem `prev` (o hash da anterior) e `hash` (SHA-256 de `prev` mais o
JSON canônico da linha). `capistrum verify` percorre a corrente e aponta a primeira linha que não encaixa.
