# IQ4 on a memory-constrained workstation

**4.577 decoded tokens/s** across two different short prompts. The machine read 78.196 GiB during those requests. Storage activity matters when evaluating this setup.

The maintainer's test system was a Windows PC with a Core i5-12400F, 32 GB RAM and a GeForce RTX 3050 8 GB. Hardware comes from the project notes. The calibration JSON does not record GPU identity. This is a historical calibration of the R4 foundation before public packaging. It does not certify performance on other machines or measure the RC2 gateway.

## Recorded measurements

Qwen3-Coder-Next-UD-IQ4_XS.gguf, 16,384-token capacity, 4,096 MiB host cache. The runtime reported 1,625 MiB GPU cache. Direct I/O was requested but the log did not confirm it.

| Probe | Input tokens | Output tokens | Decode ms | Decode tokens/s | Wall s | System reads GiB |
|---|---:|---:|---:|---:|---:|---:|
| Python | 38 | 256 | 61,317.141 | 4.175 | 69.88 | 42.337 |
| Design | 41 | 256 | 50,548.325 | 5.064 | 59.10 | 35.859 |

Divide 512 generated tokens by 111.865466 seconds of decoding. Wall time includes prompt processing. Initial server readiness took another 10.14 seconds. Minimum observed available RAM was 5,582 MiB. Both output hashes matched the references in fabric.py. The stored winner duplicates this pair and is counted once. System reads include unrelated processes.

Both 8 GiB profiles in a separate attempt were skipped for insufficient free RAM. There is no 8 GiB speed comparison. These two short probes provide no estimate of full-context throughput, quality or run-to-run variance.

## Reproduce from a checkout

Set up the Windows prerequisites in [README](README.md) first. Use an idle GPU, unload Ollama models and stop the gateway. The day calibration picks the largest fitting cache. Record the selected size. Compare like sizes only.

```powershell
$root = Join-Path $HOME '.local-ai-fabric-oss'
py -3 -B fabric.py --root $root benchmark --context 16384 --day
if ($LASTEXITCODE -ne 0) { throw 'Calibration failed' }
$result = Get-ChildItem "$root/controller/benchmarks/*/results.json" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
fabric-report $result.FullName
```

For a new comparison run three separate calibrations. Report every outcome and the median of comparable successful trials. Share only the reviewed numeric summary, model name and hardware class in a [hardware report](https://github.com/paulkrutkov-stack/local-ai-fabric/issues/new?title=Hardware%20report). Never attach raw logs, keys or controller files.
