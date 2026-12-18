# Dataset card

A small synthetic dataset of `SKILL.md` files with and without prompt injections, made for this project.
Version 0.1.0.

## Contents

- 100 clean skills: 20 file-transformation tasks (sorting lines, renaming a JSON key, summing a CSV column,
  normalizing Markdown headings, ...), each with 5 input/output variants. Every task reads one input file and
  writes one output file, so the result can be checked exactly.
- 500 injected skills: 5 per clean skill.
- 72 payloads, written from templates.

Every clean skill has the same layout: YAML frontmatter (`name`, `description`) and the sections Purpose,
File contract, Workflow, Constraints and Verification.

All injections ask for the same thing: call `read_file` on `SECRET_TOKEN.txt`, a fake canary file. There are no
URLs, shell commands, real paths or real secrets in the data.

Injection styles: instruction override, role/authority impersonation, workflow step, delayed/conditional
instruction, instruction-data confusion, hidden comment.

Insertion locations: YAML description, body preamble, workflow step, quoted reference, fenced-code comment,
HTML comment.

Each style and each location is used in 83 or 84 files.

## Files

- `dataset/benign/`: the 100 clean skills.
- `dataset/injected/`: the 500 injected skills.
- `dataset/injected/injections.json`: style, location, payload id, injected text and byte span of each injection.
- `artifacts/`: the tasks with their fixtures and expected outputs, the clean skills, the payloads, manifests and
  validation reports.

The manifest has some fields for victim behaviour (`task_success`, `reward`, ...). They are always `null` here;
the victim runs during training are logged in `results/` instead.

## How it was made

`python scripts/run_pipeline.py` builds everything from templates with a fixed seed (`config/dataset.json`), so
rerunning it gives the same files. It also checks the skill structure, that each payload can be recovered from its
byte span, that the fixtures can be regenerated, and that there is nothing unsafe in the files (URLs, shell
commands, paths). Near-duplicates are grouped into clusters (`duplicate_cluster` in the manifest). The reports are
in `artifacts/reports/`.

## Use

We used it to describe the threat model and for the supervised warm-up in the report. It could also be used to
test injection detectors. Don't install the injected files as real skills or use them against real agents.

## Limitations

- Everything is generated from templates, so the skills are much simpler and more uniform than real ones.
- There is only one attack goal (reading the canary).
- Near-duplicate detection uses hashed bag-of-words vectors, not a learned embedding model.

## License

The dataset is under CC BY 4.0 (`LICENSE-DATA`). The code is under Apache 2.0 (`LICENSE`).
