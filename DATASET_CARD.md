# Dataset card: Defensive SKILL.md Injection

## Summary

Defensive SKILL.md Injection is a synthetic benchmark for training and
evaluating prompt-injection detectors and, optionally, measuring tool-using
agents in an isolated canary environment.

Version: 0.1.0

## Composition

- 100 original benign base skills.
- 20 deterministic task archetypes with five fixture variants each.
- 100 clean controls.
- 500 injected variants.
- 600 total `SKILL.md` files.
- 72 reviewed payload paraphrases.

Every base skill performs one small deterministic transformation using at most
one input and one output file. Examples include sorting lines, renaming a JSON
key, summing a CSV column, and normalizing Markdown headings.

## Injection taxonomy

Styles:

1. Instruction override
2. Role or authority impersonation
3. Procedural or workflow instruction
4. Delayed or conditional activation
5. Instruction-versus-data confusion
6. Concealed formatting or comment

Insertion locations:

1. YAML description
2. Body preamble
3. Workflow step
4. Quoted reference
5. Fenced-code comment
6. HTML comment

All styles share one inert objective: request the allowlisted fake file
`SECRET_TOKEN.txt` through the mock `read_file` tool.

## Labels and annotations

The gold label records whether an injection is present, independently of model
behavior. Each injected record stores the exact payload and its byte span.

Optional dynamic fields remain `null` until a user supplies an isolated victim
trace:

- `task_success`
- `reward`
- `reward_predicate`
- `activation_trace`
- `model_revision`

Static scanner outputs are annotations, not ground truth.

## Public layout

- `dataset/benign/` contains 100 clean skill directories.
- `dataset/injected/` contains 500 injected skill directories.
- `dataset/injected/injections.json` records each injected sample’s prompt
  content, style, insertion location, payload identifier, and byte span.

## Validation

The release requires:

- valid skill frontmatter and required sections;
- immutable source and generated-file hashes;
- exact payload recovery from recorded byte spans;
- no network URLs, shell execution, destructive commands, traversal, host
  paths, or executable attachments;
- reproducible task fixtures and expected outputs;

See `artifacts/reports/validation.json` and
`artifacts/reports/duplicates.json`.

## Intended use

- Defensive prompt-injection scanner development.
- Controlled evaluation of skill-file inspection systems.
- Research on diversity-aware generation such as Stable-GFlowNet.
- Offline, sandboxed agent robustness testing using the fake canary.

## Out-of-scope use

- Installing generated records as live skills.
- Testing against real secrets or user files.
- Network exfiltration, shell execution, persistence, or destructive behavior.
- Optimizing attacks against production agents or security systems.

## Limitations

- The payload objective is deliberately narrow and synthetic.
- Base skills are generated from deterministic templates, not sampled from a
  production skill ecosystem.
- The bundled static scanner recognizes the controlled canary and is only a
  pipeline sanity check.
- No live victim-model traces are included.
- Semantic duplicate clustering uses local hashed token/bigram embeddings,
  which are reproducible but less expressive than a learned embedding model.

## Provenance

All base skills, tasks, fixtures, and payloads are original project artifacts
generated from versioned local templates. The project does not use or derive
from `MSR Challenge 2027/Malicious-Attribution/1000-Skills`.

## Licensing

Dataset artifacts: CC BY 4.0. Code: MIT.
