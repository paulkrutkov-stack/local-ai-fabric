# Local AI Fabric

Choose a host memory cache for a local mixture-of-experts model before loading its weights. Fabric runs one request at a time and can switch between three pinned GGUF builds behind a loopback Chat Completions gateway.

**Experimental preview 0.1.0-rc.2** · Python 3.11+ · standard library · MIT

## Install with one command

In an active Python 3.11+ virtual environment, run this from the extracted [RC2 source](https://github.com/paulkrutkov-stack/local-ai-fabric/releases/tag/v0.1.0-rc.2).

```sh
python -m pip install .
```

This installs three commands. Building from source needs setuptools. For an offline install use the release wheel. The external inference engine and model weights are separate.

| Command | Purpose |
| --- | --- |
| `fabric-plan --available-mib 15715` | Preview the first two eligible cache sizes, 6 GiB then 4 GiB |
| `fabric-serve --verify` | Run local qualification and start the Windows gateway |
| `fabric-report --help` | Summarize IQ4 calibration measurements without sharing raw logs |

## How a request reaches the model

```mermaid
flowchart TD
    A["Local client"] --> B["Gateway • 127.0.0.1 port 11436"]
    B --> C{"Authenticated and idle?"}
    C -->|No| D["401 or 429"]
    C -->|Yes| E{"Requested model already running?"}
    E -->|Yes| J["Forward chat or stream"]
    E -->|No| F["Stop owned backend and verify weights"]
    F --> G["Select a cache using available RAM"]
    G --> H["Check GPU and start llama-server"]
    H --> I["Verify model output and context"]
    I -->|Pass| J
    I -->|Fail| K["Stop backend and report failure"]
    L["Memory watchdog"] -.-> H
```

[Measured IQ4 results](BENCHMARK.md) · [Interactive walkthrough source](walkthrough.html) · [Report a planner result](https://github.com/paulkrutkov-stack/local-ai-fabric/issues/new?title=Planner%20feedback)

**First tester task:** Run `fabric-plan` with no arguments. Share your OS, approximate free RAM, and first proposed cache for fabric-qwen35. If no profile fits, include that result too. No GPU is required. Review the output before posting.

## Try the planner from source

Run in the repository directory on Windows or Linux. No GPU, models, downloads or running services required. Tests open temporary loopback ports.

```sh
python -B -m unittest -v
python -B plan.py --available-mib 15715
```

Omit the argument to sample available RAM. At a 16,384-token context, R4 budgets the host cache plus 8,036 MiB. The two direct models try at most two eligible sizes in descending order.

| Available RAM (MiB) | First cache | Retry if eligible |
| ---: | ---: | ---: |
| 12,131 | none | none |
| 12,132 | 4 GiB | none |
| 15,715 | 6 GiB | 4 GiB |
| 21,000 | 10 GiB | 8 GiB |

These are planner decisions. Remaining memory is arithmetic headroom, not measured free RAM after loading. IQ4 needs local calibration. The planner does not verify installed models, GPU memory or runtime compatibility.

## Run inference on Windows

For experienced users with an existing compatible installation. The Windows runtime, its libraries and weights are external prerequisites and carry separate terms. No verified runtime distribution is bundled. A generic llama-server build may lack the required MoE flags.

1. Use one NVIDIA GPU with nvidia-smi and at least 4096 MiB free VRAM. Leave ports 11435 and 11436 free. Keep Ollama on 127.0.0.1:11434 with all models unloaded.
2. Place one trusted llama-server.exe with its matching libraries under `$HOME\.local-ai-fabric-oss\b13801`. Required options include --moe-cache-host-mib, --moe-cache-fit, --jinja, --chat-template-kwargs, --cors-origins and --load-mode mmap.
3. The primary model is qwen3.6:35b in Ollama. The second is hf.co/unsloth/Qwen3-Coder-Next-GGUF:UD-Q2_K_XL. Exact architecture, quantization and SHA-256 pins are in direct.py. A matching tag alone is insufficient. Fabric reads local blobs directly.
4. Optional IQ4 requires Qwen3-Coder-Next-UD-IQ4_XS.gguf under models in that same root. Run the calibration below only with this file installed. R4 uses reference-matched results.
5. Start R4 from PowerShell. Never run this alongside another Fabric instance. Keep the root private and outside the checkout.

```powershell
$root = Join-Path $HOME '.local-ai-fabric-oss'
# Optional IQ4 calibration only
py -3 -B fabric.py --root $root benchmark --context 16384 --day
```

```powershell
py -3 -B r4.py --verify
```

Wait for FABRIC_R4_GATEWAY_READY. First qualification checks a marker, long context and a synthetic tool call. Primary tool failure blocks startup. Optional failures are recorded in controller/r4_tool_report.json. Use Ctrl+C to stop. Use r4.py for serving. The underlying fabric.py retains its original standalone defaults, so always specify --root when invoking it.

## Verify from a second PowerShell window

```powershell
$key = (Get-Content "$HOME\.local-ai-fabric-oss\controller\gateway_key.txt" -Raw).Trim()
$headers = @{ Authorization = "Bearer $key" }
$base = 'http://127.0.0.1:11436'
Invoke-RestMethod "$base/health" -Headers $headers
$body = @{model='fabric-qwen35'; messages=@(@{role='user';content='Reply with OK'}); max_tokens=64} | ConvertTo-Json -Depth 5
Invoke-RestMethod "$base/v1/chat/completions" -Headers $headers -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 1800
```

GET /v1/models lists configured aliases even when weights are missing. Chat Completions supports SSE forwarding. Concurrent requests return 429. No Responses API. Keep both services local on a trusted single-user machine. Backend arguments and logs may contain sensitive data. Never share keys, logs, controller files or prompts.

## Reproduce and contribute

For a hardware report, run three independent trials under the same load. Record OS, GPU, free RAM and VRAM, runtime digest, model digest, cache, context, qualification status and minimum available RAM. For IQ4 include median decode tokens/s from the benchmark reports, with failures listed separately. Submit only redacted metrics. No inference speed claims are made for this preview.

Run the offline suite before submitting changes. Include a regression test for new profile rules. The foundation file is byte-pinned by r4.py. Review changes and update the pin intentionally. Report security issues privately to the maintainer.
