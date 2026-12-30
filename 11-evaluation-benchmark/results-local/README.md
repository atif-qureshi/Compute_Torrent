# Local and simulated results

Not measurements of ComputeTorrent on real providers. Do not copy these into the thesis result tables (docs/comparing Benchmark.md, 4.4).

The planner scenario was chosen by hand: one far provider that fits all layers and three close ones that fit three each. Sun gains less when all providers are alike and close together.

Planners
(real Petals servers on one computer; small random model; emulated distances; milliseconds, mean ± std)

| Planner | Layers | Planning | Per token | First token | Remaining token |
|---|---|---|---|---|---|
| baseline | far 0-1, middle 2-3, near-1 4-5, near-2 6-6, near-3 7-7 | 0.8 | 264.4 ± 0.7 | 520.3 ± 20.7 | 256.1 ± 0.4 |
| petals | far 0-7 | 3.0 | 152.2 ± 1.0 | 287.3 ± 5.0 | 147.8 ± 0.8 |
| sun | near-3 0-2, near-2 3-5, near-1 6-7 | 1.6 | 68.7 ± 2.5 | 146.3 ± 14.4 | 66.2 ± 3.0 |
petals: 42% less time per token than baseline
sun: 74% less time per token than baseline

Networks (200-token prompt)
(real Petals servers on one computer; small random model; emulated distances; milliseconds, mean ± std)

| Network | Compression | Per token | First token | Remaining token |
|---|---|---|---|---|
| 1 Gbit/s, 5 ms | none | 74.1 ± 1.0 | 484.3 ± 41.5 | 60.9 ± 1.1 |
| 1 Gbit/s, 5 ms | float16 | 72.3 ± 1.8 | 421.3 ± 23.6 | 61.0 ± 1.2 |
| 1 Gbit/s, 5 ms | 8bit | 87.1 ± 1.5 | 872.0 ± 63.7 | 61.8 ± 1.1 |
| 100 Mbit/s, 5 ms | none | 81.3 ± 3.8 | 710.0 ± 26.6 | 61.1 ± 3.1 |
| 100 Mbit/s, 5 ms | float16 | 75.4 ± 2.7 | 582.3 ± 15.5 | 59.1 ± 3.0 |
| 100 Mbit/s, 5 ms | 8bit | 85.0 ± 1.0 | 899.3 ± 33.6 | 58.8 ± 0.5 |
| 100 Mbit/s, 100 ms | none | 316.8 ± 1.4 | 1995.3 ± 18.8 | 262.6 ± 1.1 |
| 100 Mbit/s, 100 ms | float16 | 303.3 ± 2.3 | 1594.3 ± 79.7 | 261.6 ± 1.1 |
| 100 Mbit/s, 100 ms | 8bit | 311.8 ± 1.6 | 1836.7 ± 29.3 | 262.6 ± 0.8 |

Users at the same time (every user's client runs here too and shares the CPU)
(real Petals servers on one computer; small random model; emulated distances; milliseconds, mean ± std)

| Users | Routes | Per token | First token | Remaining token |
|---|---|---|---|---|
| 1 | one route | 92.0 ± 0.0 | 181.0 ± 0.0 | 89.2 ± 0.0 |
| 2 | one route | 93.0 ± 0.0 | 158.0 ± 9.9 | 90.9 ± 0.3 |
| 2 | two routes | 93.8 ± 1.6 | 195.0 ± 14.1 | 90.5 ± 1.2 |
| 4 | one route | 97.4 ± 0.8 | 170.5 ± 10.1 | 95.0 ± 0.7 |
| 4 | two routes | 102.2 ± 0.7 | 193.7 ± 16.1 | 99.2 ± 0.9 |

Recovery
(real Petals servers on one computer; small random model; emulated distances; the text was the same every time)

| Method | Seconds until the next token |
|---|---|
| failed stage only | 1.30 ± 0.02 (3 runs) |
| restart from generated tokens | 5.11 ± 0.27 (3 runs) |

## Simulation of Sun et al.'s setup, fixed start-up delay: none

SIMULATED, not measured. Seconds, mean (std) over 20 runs; fixed start-up delay: none
| Client | req/s | Tokens | Planner | Per token | First token | Remaining token | Waiting | Planning | Paper's simulator |
|---|---|---|---|---|---|---|---|---|---|
| cluster0 | 0.1 | 64 | petals | 1.51 (0.31) | 5.7 | 1.44 | 0.0 | 0.0010 |  |
| cluster0 | 0.1 | 64 | baseline | 2.29 (0.00) | 8.8 | 2.19 | 0.0 | 0.0005 |  |
| cluster0 | 0.1 | 64 | sun | 0.66 (0.00) | 3.0 | 0.63 | 0.1 | 0.0114 |  |
| cluster0 | 0.1 | 128 | petals | 1.48 (0.31) | 6.1 | 1.44 | 0.3 | 0.0009 |  |
| cluster0 | 0.1 | 128 | baseline | 2.24 (0.00) | 8.8 | 2.19 | 0.0 | 0.0008 |  |
| cluster0 | 0.1 | 128 | sun | 0.65 (0.01) | 3.6 | 0.63 | 0.7 | 0.0176 |  |
| cluster0 | 0.5 | 64 | petals | 1.64 (0.38) | 14.1 | 1.45 | 8.3 | 0.0015 |  |
| cluster0 | 0.5 | 64 | baseline | 2.29 (0.00) | 8.8 | 2.19 | 0.0 | 0.0009 |  |
| cluster0 | 0.5 | 64 | sun | 0.66 (0.00) | 3.0 | 0.63 | 0.2 | 0.0179 |  |
| cluster0 | 0.5 | 128 | petals | 3.25 (0.72) | 229.4 | 1.47 | 223.5 | 0.0015 |  |
| cluster0 | 0.5 | 128 | baseline | 2.87 (0.05) | 89.7 | 2.19 | 80.9 | 0.0008 |  |
| cluster0 | 0.5 | 128 | sun | 0.64 (0.00) | 3.0 | 0.63 | 0.2 | 0.0176 |  |
| cluster1 | 0.1 | 64 | petals | 1.35 (0.34) | 5.6 | 1.29 | 0.0 | 0.0014 |  |
| cluster1 | 0.1 | 64 | baseline | 2.10 (0.00) | 8.6 | 2.00 | 0.0 | 0.0008 |  |
| cluster1 | 0.1 | 64 | sun | 0.47 (0.00) | 2.7 | 0.44 | 0.0 | 0.0169 |  |
| cluster1 | 0.1 | 128 | petals | 1.32 (0.34) | 5.7 | 1.29 | 0.1 | 0.0014 |  |
| cluster1 | 0.1 | 128 | baseline | 2.05 (0.00) | 8.6 | 2.00 | 0.0 | 0.0008 |  |
| cluster1 | 0.1 | 128 | sun | 0.46 (0.00) | 3.3 | 0.44 | 0.6 | 0.0173 |  |
| cluster1 | 0.5 | 64 | petals | 1.42 (0.38) | 9.2 | 1.29 | 3.6 | 0.0015 |  |
| cluster1 | 0.5 | 64 | baseline | 2.10 (0.00) | 8.6 | 2.00 | 0.0 | 0.0008 |  |
| cluster1 | 0.5 | 64 | sun | 0.47 (0.00) | 2.7 | 0.44 | 0.0 | 0.0175 |  |
| cluster1 | 0.5 | 128 | petals | 2.99 (0.88) | 211.9 | 1.34 | 206.0 | 0.0015 |  |
| cluster1 | 0.5 | 128 | baseline | 2.64 (0.03) | 84.4 | 2.00 | 75.8 | 0.0008 |  |
| cluster1 | 0.5 | 128 | sun | 0.46 (0.01) | 3.3 | 0.44 | 0.7 | 0.0173 |  |
| cluster2 | 0.1 | 64 | petals | 1.16 (0.18) | 5.4 | 1.10 | 0.0 | 0.0015 |  |
| cluster2 | 0.1 | 64 | baseline | 1.72 (0.00) | 8.2 | 1.62 | 0.0 | 0.0008 |  |
| cluster2 | 0.1 | 64 | sun | 0.66 (0.00) | 3.0 | 0.63 | 0.1 | 0.0170 |  |
| cluster2 | 0.1 | 128 | petals | 1.13 (0.17) | 5.4 | 1.10 | 0.0 | 0.0014 |  |
| cluster2 | 0.1 | 128 | baseline | 1.67 (0.00) | 8.2 | 1.62 | 0.0 | 0.0008 |  |
| cluster2 | 0.1 | 128 | sun | 0.65 (0.01) | 3.5 | 0.63 | 0.7 | 0.0174 |  |
| cluster2 | 0.5 | 64 | petals | 1.17 (0.18) | 5.5 | 1.10 | 0.1 | 0.0015 |  |
| cluster2 | 0.5 | 64 | baseline | 1.72 (0.00) | 8.2 | 1.62 | 0.0 | 0.0007 |  |
| cluster2 | 0.5 | 64 | sun | 0.66 (0.00) | 3.0 | 0.63 | 0.2 | 0.0117 |  |
| cluster2 | 0.5 | 128 | petals | 2.33 (0.42) | 158.6 | 1.10 | 153.0 | 0.0010 |  |
| cluster2 | 0.5 | 128 | baseline | 2.08 (0.02) | 60.3 | 1.62 | 52.1 | 0.0005 |  |
| cluster2 | 0.5 | 128 | sun | 0.65 (0.01) | 3.7 | 0.63 | 0.9 | 0.0117 |  |

## Simulation of Sun et al.'s setup, fixed start-up delay: paper

SIMULATED, not measured. Seconds, mean (std) over 20 runs; fixed start-up delay: paper
| Client | req/s | Tokens | Planner | Per token | First token | Remaining token | Waiting | Planning | Paper's simulator |
|---|---|---|---|---|---|---|---|---|---|
| cluster0 | 0.1 | 64 | petals | 5.41 (0.31) | 255.7 | 1.44 | 0.0 | 0.0013 | 5.33 / 252.61 / 1.4 |
| cluster0 | 0.1 | 64 | baseline | 6.20 (0.00) | 258.8 | 2.19 | 0.0 | 0.0007 |  |
| cluster0 | 0.1 | 64 | sun | 1.80 (0.04) | 71.2 | 0.70 | 7.9 | 0.0172 | 1.59 / 73.51 / 0.45 |
| cluster0 | 0.1 | 128 | petals | 5.58 (0.86) | 527.3 | 1.47 | 271.4 | 0.0012 | 4.74 / 427.72 / 1.41 |
| cluster0 | 0.1 | 128 | baseline | 4.24 (0.07) | 264.5 | 2.19 | 5.7 | 0.0006 |  |
| cluster0 | 0.1 | 128 | sun | 1.31 (0.05) | 81.7 | 0.68 | 18.5 | 0.0145 | 0.92 / 60.91 / 0.45 |
| cluster0 | 0.5 | 64 | petals | 7.97 (0.52) | 417.0 | 1.48 | 161.0 | 0.0007 |  |
| cluster0 | 0.5 | 64 | baseline | 6.20 (0.00) | 258.8 | 2.19 | 0.0 | 0.0006 |  |
| cluster0 | 0.5 | 64 | sun | 2.02 (0.07) | 80.7 | 0.77 | 17.0 | 0.0113 |  |
| cluster0 | 0.5 | 128 | petals | 7.93 (0.70) | 827.5 | 1.47 | 571.6 | 0.0008 |  |
| cluster0 | 0.5 | 128 | baseline | 5.68 (0.06) | 449.3 | 2.19 | 190.5 | 0.0005 |  |
| cluster0 | 0.5 | 128 | sun | 1.34 (0.04) | 92.2 | 0.63 | 29.3 | 0.0111 |  |
| cluster1 | 0.1 | 64 | petals | 5.26 (0.34) | 255.6 | 1.29 | 0.0 | 0.0008 |  |
| cluster1 | 0.1 | 64 | baseline | 6.01 (0.00) | 258.6 | 2.00 | 0.0 | 0.0005 |  |
| cluster1 | 0.1 | 64 | sun | 1.61 (0.05) | 72.4 | 0.49 | 9.5 | 0.0179 |  |
| cluster1 | 0.1 | 128 | petals | 5.26 (0.90) | 503.9 | 1.34 | 248.1 | 0.0015 | 4.58 / 424.94 / 1.27 |
| cluster1 | 0.1 | 128 | baseline | 4.03 (0.05) | 261.7 | 2.00 | 3.1 | 0.0008 |  |
| cluster1 | 0.1 | 128 | sun | 1.26 (0.07) | 94.9 | 0.53 | 31.8 | 0.0194 | 0.83 / 72.06 / 0.26 |
| cluster1 | 0.5 | 64 | petals | 7.77 (0.56) | 412.8 | 1.34 | 157.0 | 0.0015 |  |
| cluster1 | 0.5 | 64 | baseline | 6.01 (0.00) | 258.6 | 2.00 | 0.0 | 0.0008 |  |
| cluster1 | 0.5 | 64 | sun | 2.01 (0.09) | 89.0 | 0.63 | 25.4 | 0.0171 |  |
| cluster1 | 0.5 | 128 | petals | 7.57 (0.83) | 798.9 | 1.34 | 543.1 | 0.0014 |  |
| cluster1 | 0.5 | 128 | baseline | 5.39 (0.01) | 436.5 | 2.00 | 177.9 | 0.0007 |  |
| cluster1 | 0.5 | 128 | sun | 1.39 (0.04) | 119.8 | 0.45 | 57.1 | 0.0176 |  |
| cluster2 | 0.1 | 64 | petals | 5.07 (0.18) | 255.4 | 1.10 | 0.0 | 0.0014 |  |
| cluster2 | 0.1 | 64 | baseline | 5.63 (0.00) | 258.2 | 1.62 | 0.0 | 0.0007 |  |
| cluster2 | 0.1 | 64 | sun | 1.68 (0.02) | 65.8 | 0.66 | 2.5 | 0.0173 |  |
| cluster2 | 0.1 | 128 | petals | 4.72 (0.58) | 464.4 | 1.10 | 208.9 | 0.0014 | 4.07 / 404.42 / 0.91 |
| cluster2 | 0.1 | 128 | baseline | 3.63 (0.01) | 258.6 | 1.62 | 0.4 | 0.0008 |  |
| cluster2 | 0.1 | 128 | sun | 1.19 (0.01) | 68.9 | 0.65 | 5.7 | 0.0175 | 0.92 / 60.91 / 0.45 |
| cluster2 | 0.5 | 64 | petals | 7.30 (0.26) | 397.7 | 1.10 | 142.1 | 0.0014 |  |
| cluster2 | 0.5 | 64 | baseline | 5.63 (0.00) | 258.2 | 1.62 | 0.0 | 0.0008 |  |
| cluster2 | 0.5 | 64 | sun | 1.82 (0.07) | 72.6 | 0.70 | 8.9 | 0.0194 |  |
| cluster2 | 0.5 | 128 | petals | 7.03 (0.41) | 760.1 | 1.10 | 504.5 | 0.0014 |  |
| cluster2 | 0.5 | 128 | baseline | 4.84 (0.04) | 413.8 | 1.62 | 155.6 | 0.0008 |  |
| cluster2 | 0.5 | 128 | sun | 1.37 (0.03) | 92.6 | 0.65 | 29.5 | 0.0189 |  |
