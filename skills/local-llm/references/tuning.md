# Memory, mixture-of-experts and context

## What counts as memory
- A discrete GPU's own memory is fast; keep about 1 GiB of it for the desktop.
- An integrated GPU borrows system RAM. It adds nothing, so it is left out of the budget.
- Unified memory (Apple silicon, Strix Halo, DGX Spark) is a single pool shared with everything else.
- About 8 GiB of RAM is left for the operating system, editor, build and browser.

## Why mixture-of-experts
Only a few experts run for each token. With the experts in RAM and the rest on the GPU, a 35B model can be usable on an
8 GB card, where a dense model of the same size would not be. Which experts run is decided token by token, so nothing can
load "the right ones" for a task in advance. llama.cpp can instead keep recently used experts in GPU memory
(`--moe-cache-mib`, or `--moe-cache-fit` to size it), which warms up over the first requests. Whether that helps on a given
machine is measured by `tune`, not assumed. `--n-cpu-moe N` keeps the experts of the first N layers in RAM.

## Context
65536 tokens is the target and 32768 the floor for agent work: the system prompt and tool definitions alone can use
10-20k. Below the floor, a smaller quantisation and then a smaller model are better than a shorter context. The KV cache
grows with the context, so `models estimate` should be run at the context that will be used.

## Speed
Under about 8 generated tokens per second an agent feels stuck. Long prompts also have to be read on each new turn, so the
time to the first token matters as much as the rate.

## Quantisation
Q4_K_M is the usual balance. Q3 variants save a few GB at some cost in tool-call reliability, which `tune` checks.
