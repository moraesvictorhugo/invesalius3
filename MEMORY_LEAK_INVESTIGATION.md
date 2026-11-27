# Vazamento de RAM na RTX 5060 Ti

**Branch:** `fix/nvidia-thread-churn-memory-growth` · **Commit:** `d34b09a7` · **Base:** `master` (`70f9b54d`)

## Resumo

| | |
|---|---|
| **Sintoma** | ≈ 250 MB/min de RAM durante a neuronavegação com a bobina em movimento |
| **Causa** | O driver NVIDIA retém ≈ 2,3 KB por thread criada; os filtros das fatias 2D criavam ~1.800 threads/s |
| **Correção** | Os filtros de cor das fatias 2D rodam na thread chamadora, sem criar threads |
| **Resultado** | −0,05 MB/min em 10,5 min de navegação real (IC95% −0,19 a +0,10) |

## Ambiente afetado

| Componente | Versão |
|---|---|
| GPU / driver | NVIDIA GeForce RTX 5060 Ti (Blackwell) · driver 621.40 |
| CPU | Intel Core i9-14900KF · 32 threads lógicas |
| Software | Windows 11 · Python 3.12.16 · VTK 9.3.0 · wxPython 4.2.5 |

Observações de campo que a explicação precisa cobrir:

- só cresce com a bobina em movimento;
- estabiliza com ela parada, mas não devolve a memória;
- cresce mais com `sleep_nav` menor;
- não reproduz em outros PCs;
- um perfil do `python.exe` no Painel NVIDIA reduziu o crescimento sem resolver.

## Mecanismo

1. **A bobina se move.** A thread de navegação despacha a pose para a thread principal via `wx.CallAfter`. Há backpressure: fila de tamanho 1 e um despacho pendente.
2. **A fatia muda nas 3 vistas.** A mensagem `"Update slices position"` leva a `viewer_slice.ChangeSliceNumber → set_slice_number → Slice.GetSlices`.
3. **Cada troca de fatia roda filtros VTK.** São 2 filtros por vista, ou 4 com máscara visível: `do_ww_wl`, `do_colour_image`, `do_colour_mask` e `do_blend`, que usam `vtkImageMapToWindowLevelColors`, `vtkImageMapToColors` e `vtkImageBlend`.
4. **Cada `Update()` cria e destrói 31 threads.** No VTK 9.3, `vtkThreadedImageAlgorithm` usa `vtkMultiThreader` por padrão (SMP desligado, 32 threads = núcleos lógicos). As threads vivem só durante a chamada.
5. **O driver NVIDIA retém ≈ 2,3 KB por thread criada** enquanto há um contexto OpenGL ativo. Uma troca de fatia cria ≈ 190 threads, o que dá ≈ 440 KB perdidos por troca.

A conta fecha: 4,17 MB/s de crescimento correspondem a ≈ 1.770 threads/s, ou cerca de 10 trocas de fatia por vista por segundo. É compatível com a navegação em movimento.

A cadeia explica cada observação:

- **Parado:** a fatia não muda, então os filtros não rodam.
- **`sleep` menor:** mais trocas de fatia por segundo.
- **Só neste PC:** o i9 cria 31 threads por filtro, onde CPUs menores criam poucas, e o vazamento depende deste driver.

## Evidências

### 1. Reprodução mínima, fora do InVesalius

Cada variante roda em um subprocesso limpo e cria 192.000 threads (6.000 × 32). Nenhuma chama `SwapBuffers` no laço.

| Variante | Contexto OpenGL | RAM privada retida |
|---|---|---:|
| Filtro VTK, 32 threads por execução | não | +0,9 MB |
| Filtro VTK, 32 threads por execução | sim (NVIDIA) | **+432 MB** |
| Mesmo filtro, 1 thread | sim (NVIDIA) | 0 MB |
| Mesmo filtro, pool persistente (SMP/STDThread) | sim (NVIDIA) | 0 MB |
| Threads Python vazias (`threading.Thread`) | não | 0 MB |
| Threads Python vazias (`threading.Thread`) | sim (NVIDIA) | **+436 MB** |

O vazamento não depende do VTK nem do código das threads. Qualquer thread criada depois que o driver OpenGL da NVIDIA é carregado deixa ≈ 2,3 KB para trás. O defeito está no driver; o InVesalius só o disparava em alta frequência.

```python
# Reprodução mínima. Sem a janela OpenGL: ≈ 0 MB. Com ela: ≈ +436 MB nesta máquina.
import threading, psutil
from vtkmodules.vtkRenderingCore import vtkRenderWindow, vtkRenderer
import vtkmodules.vtkRenderingOpenGL2

rw = vtkRenderWindow(); rw.AddRenderer(vtkRenderer()); rw.Render()  # cria o contexto OpenGL
proc = psutil.Process(); base = proc.memory_info().private
for _ in range(6000):
    threads = [threading.Thread(target=lambda: None) for _ in range(32)]
    for t in threads: t.start()
    for t in threads: t.join()
print((proc.memory_info().private - base) / 2**20, "MB")
```

### 2. Código real do InVesalius, antes e depois

Um script chama os métodos reais de `Slice` (3 vistas, imagem e máscara, 3.000 trocas de fatia) com uma janela OpenGL NVIDIA aberta.

| Rodada | RAM retida | Tempo por troca de fatia |
|---|---:|---:|
| Antes, rodada 1 | +72,8 MB | 25,5 ms |
| Antes, rodada 2 | +464,3 MB | 25,6 ms |
| Depois, rodadas 1 e 2 | −0,1 MB | 1,9 ms |

Antes da correção, a quantidade retida varia entre rodadas (comportamento interno do driver), mas é sempre positiva. Depois, é zero nas duas.

### 3. Navegação real com a correção

O InVesalius rodou a branch com movimento amplo e contínuo da bobina. A RAM privada foi amostrada a cada 5 s com `psutil`.

| Medida | Valor |
|---|---|
| Janela de movimento | 18:26:00 → 18:36:33 (10,5 min, 122 amostras) |
| Inclinação da RAM privada (regressão linear) | **−0,05 MB/min** (IC95% −0,19 a +0,10) |
| Faixa da RAM privada | 3.251 a 3.262 MB, ainda 3.251 MB no minuto 13 |
| VRAM dedicada / compartilhada | 461 / 104 MB, constantes |
| Threads do processo | 75 a 78 (antes: picos de +31) |
| Referência sem correção | ≈ 250 MB/min, ou ≈ 2,6 GB no mesmo intervalo |

## A correção

Em `invesalius/data/slice_.py`, uma função limita a 1 thread os filtros que colorem e misturam a fatia exibida. Ela é chamada antes de cada `Update()`, em 7 pontos:

- `do_ww_wl` (3 ramos);
- `do_colour_image`;
- `do_colour_mask`;
- `do_custom_colour`;
- `do_blend`.

Todos esses métodos só são usados por `GetSlices`, na thread principal.

```python
SLICE_FILTER_SINGLE_THREAD_MAX_PIXELS = 1024 * 1024


def _configure_slice_filter_threads(algorithm, imagedata: "vtkImageData") -> None:
    if imagedata.GetNumberOfPoints() <= SLICE_FILTER_SINGLE_THREAD_MAX_PIXELS:
        algorithm.SetNumberOfThreads(1)
```

Com `SetNumberOfThreads(1)`, o `vtkMultiThreader` faz o trabalho na própria thread chamadora e não cria threads. Os filtros são operações por pixel, então a saída é idêntica bit a bit.

### Por que o limite de 1024 × 1024

Tempos da cadeia completa de 4 filtros por fatia:

| Fatia | 32 threads (antes) | 1 thread | Saída |
|---|---:|---:|---|
| 256 × 256 (RM típica) | 4,16 ms | 0,60 ms | idêntica |
| 512 × 512 (TC típica) | 4,35 ms | 2,23 ms | idêntica |
| 1024 × 1024 | 5,02 ms | 8,04 ms | idêntica |
| 2048 × 2048 | 9,56 ms | 31,09 ms | idêntica |

Para fatias pequenas, criar e destruir 31 threads custa mais que o próprio trabalho. Até 1024² o custo extra é de no máximo ~3 ms. Acima disso, o comportamento antigo é mantido para não deixar imagens muito grandes lentas.

### Alternativas descartadas

- **Pool persistente global:** `vtkSMPTools.SetBackend("STDThread")` + `SetGlobalDefaultEnableSMP(True)`.
  - **A favor:** elimina o vazamento e foi 13× mais rápido no teste isolado.
  - **Contra:** muda o comportamento de todos os filtros SMP do VTK no processo.
  - **Contra:** o InVesalius conecta barras de progresso wx a filtros VTK (`imagedata_utils.py:103`, `polydata_utils.py:104`). Em modo SMP, o evento de progresso pode vir de uma thread do pool e chamar o wx fora da thread principal.
  - Risco de regressão alto demais para um problema localizado.
- **Front buffer opt-in** (commits `2dca0eb3` e `8c3954aa`).
  - **Não atua sobre a causa:** o vazamento acontece sem nenhuma troca de buffers.
  - **Testado com o mesmo widget wx+VTK:** captura, exportação e picking ficaram corretos.
  - **Vista em branco:** depois de minimizar/restaurar ou redimensionar a janela, a vista ficou em branco em 3 de 3 execuções (99,3% dos pixels com a cor de fundo do painel).
  - **Sem vsync:** 60 → 3.025 FPS sem limite.
- **Aumentar o `sleep` ou reduzir o FPS:** só diminui a taxa de trocas de fatia; o vazamento continua.

## Risco e compatibilidade

- **Só CPU:** a mudança acontece antes do envio da textura. Nenhuma chamada OpenGL, de driver ou de renderização foi alterada, então outras GPUs e sistemas recebem a mesma imagem de antes.
- **Nenhuma concorrência nova:** o filtro passa a rodar inteiro na thread principal, que já era quem o chamava e esperava o resultado.
- **Testes novos** em `tests/test_slice_filter_threads.py` (10 casos): limites da função, cobertura de todos os filtros de fatia e igualdade pixel a pixel com a execução multithread padrão.
- **Suíte completa:** 194 aprovados. A única falha (`test_project_extract`) também falha na `master`.

## Pendências

- **Validação:** teste longo de 30 a 60 min com ciclos de movimento e pausa, e um teste visual numa máquina com outra GPU.
- **Renderização de volume por CPU:** o `vtkFixedPointVolumeRayCastMapper`, usado quando a configuração `rendering` não pede GPU, também cria threads a cada render. Não foi alterado; recomenda-se renderização de volume por GPU durante a navegação.
- **NVIDIA:** reportar o defeito com a reprodução mínima acima.
- **Perfil NVIDIA:** foi aplicado ao `.venv\Scripts\python.exe`, que é só o lançador do uv. O processo que usa OpenGL é `AppData\Roaming\uv\python\cpython-3.12-windows-x86_64-none\python.exe`.
- **Fora do escopo, sem relação com o vazamento:**
  - condição de corrida em `app.py`: `Startup2` acessa a janela principal antes de ela existir quando a inicialização do rastreador demora;
  - entradas intermediárias instáveis na tabela de cores de máscara, que uma máscara nunca usa.
