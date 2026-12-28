# Licenses

- **Code** (`verify.py`, `harness/`): MIT, copyright 2026 Embervy. The templates in `harness/*/house/` are part of
  Embervy and stay under [its license](https://github.com/Embervy-ai/embervy/blob/main/LICENSE).
- **`results/beam/`**: contains questions, rubric points and conversation excerpts from
  [BEAM](https://huggingface.co/datasets/Mohammadta/BEAM) and
  [BEAM-10M](https://huggingface.co/datasets/Mohammadta/BEAM-10M) (Tavakoli et al.,
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)). Changes: we split the chats into sessions, shortened them, and added the
  agent's notes, answers and verdicts. This folder, including `houses/`, is CC BY-SA 4.0.
- **`results/longmemeval-s/`**: contains questions, gold answers and excerpts from
  [LongMemEval](https://github.com/xiaowu0162/LongMemEval) (Wu et al.), including longer parts of the histories in `houses/`.
  Used under the MIT license, whose notice is below. Our additions: CC BY 4.0.
- **`results/locomo-plus/`**: our answers and verdicts by case number, CC BY 4.0. The dataset has no license we could
  find, so none of its files are here.
- **Text** (`*.md`): CC BY 4.0.

The judge template in `harness/beam/stage1.py` follows the one in
[mastra-ai/observational-memory-beam](https://github.com/mastra-ai/observational-memory-beam). ExaBase's prompts are not
included; `harness/beam/ablation_bc.py` expects them from
[pastdotdev/benchmarks](https://github.com/pastdotdev/benchmarks). Answers of other systems are not copied here, only
our verdicts on them.

## Notice for LongMemEval

```
MIT License

Copyright (c) 2024 Di Wu

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
