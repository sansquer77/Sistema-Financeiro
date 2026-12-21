# Dependências browser vendorizadas

Este inventário separa o SHA-256 do arquivo efetivamente versionado do SHA-256
do artefato upstream. O primeiro é o valor verificado pelo CI em
[`SHA256SUMS`](SHA256SUMS); o segundo permite reproduzir a origem e entender
qual transformação foi aplicada.

| Biblioteca | Versão | Arquivo no repositório | SHA-256 do arquivo versionado | Artefato upstream | SHA-256 do artefato upstream | Arquivo upstream e transformação | Licença |
|---|---|---|---|---|---|---|---|
| ApexCharts | 8.10.1 | `apexcharts/8.10.1/apexcharts.min.js` | `a35d0a6e7b40acf0cdc0f8933eb4b87b1556a970f10bc2ad17cf8c9bafddafc1` | [`dist/apexcharts.min.js`](https://raw.githubusercontent.com/apexcharts/apexcharts.js/v8.10.1/dist/apexcharts.min.js) | `a35d0a6e7b40acf0cdc0f8933eb4b87b1556a970f10bc2ad17cf8c9bafddafc1` | Bytes idênticos ao arquivo upstream; pacote de origem: [`apexcharts-8.10.1.tgz`](https://registry.npmjs.org/apexcharts/-/apexcharts-8.10.1.tgz) (SHA-256 `e37c55946b64141d17d4f9084ce3912162d861c812e0aeb870a03a66f2216788`) | [`Community License`](https://apexcharts.com/license/community/) — texto oficial em `apexcharts/8.10.1/LICENSE`; projeto open source gratuito usa a exceção de redistribuição qualificada |
| IMask | 7.6.1 | `imask/7.6.1/imask.min.js` | `a4da9ab0d701c08004d9f98c17ce2129da99988afcc9da0b0ef4ab43970a8fad` | [`dist/imask.min.js`](https://unpkg.com/imask@7.6.1/dist/imask.min.js) | `7fcd7b0428e446cb8fc10a9acde63838a2af5a1cf5e1d90596e326431e489610` | A linha `//# sourceMappingURL` foi removida | MIT — texto em `imask/7.6.1/LICENSE` |
| WebLLM | 0.2.85 (legado) | `webllm/0.2.85/webllm.js` | `d93803844ef0d193059a41c18dfa2850407d4a9132199578f5808d791bf526f1` | [`web-llm-0.2.85.tgz`](https://registry.npmjs.org/@mlc-ai/web-llm/-/web-llm-0.2.85.tgz) | `d6073d44c3705f08ef20e1c09ecc0336e7f04e7337ea424efe8603b54a9b7b49` | `package/lib/index.js` (SHA `341bae95822bfee1d0fd6a0e6cd2db8613bb8edf809390ac142fba36ec17792c`), renomeado para `webllm.js` e com a linha `//# sourceMappingURL` removida | Apache-2.0 — texto em `webllm/0.2.85/LICENSE` |
| WebLLM | 0.2.89 (ativo) | `webllm/0.2.89/webllm.js` | `2655840c7eb90cd8b310a3e3394a91fae30d20012fd8274e9291d688e88325b5` | [`web-llm-0.2.89.tgz`](https://registry.npmjs.org/@mlc-ai/web-llm/-/web-llm-0.2.89.tgz) | `26cfeff1c687dbe3257a6e41db86a1ea454644e05a928e05c66f6fc7cafffd4a` | `package/lib/index.js` (SHA `2655840c7eb90cd8b310a3e3394a91fae30d20012fd8274e9291d688e88325b5`), renomeado para `webllm.js`; bytes idênticos ao arquivo upstream | Apache-2.0 — texto em `webllm/0.2.89/LICENSE` |

O source map ativo também é verificado pelo CI: `webllm/0.2.89/index.js.map`
tem SHA-256 `9f08a0aaa203b4f862a5ae89067c1e850047efbc54aefb09cfda740aea602197`.

Os arquivos desta árvore não devem ser editados manualmente. Atualizações
exigem revisão de licença, novo hash do arquivo versionado, confirmação do
artefato upstream, registro da transformação e testes de regressão conforme o
ADR-0013.
