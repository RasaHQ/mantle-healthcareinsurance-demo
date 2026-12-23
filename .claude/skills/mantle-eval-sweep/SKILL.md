---
name: mantle-eval-sweep
description: Compare model configurations for the Rasa Health Insurance assistant. Runs the scenario suite in eval/scenarios once per configuration (model, provider, reasoning effort, temperature) and reports the pass count, cost, tokens and latency of each from Langfuse and rasa's token store. Use when asked to compare LLMs or LLM settings for this assistant, to run an eval sweep, or to find the cheapest or fastest configuration that still passes.
argument-hint: "[configuration ids to run, e.g. c01 c02]"
---

# mantle-eval-sweep for the Rasa Health Insurance assistant

The sweep changes only the `assistant_llm` model group of `integrations.yml`, one configuration at a
time. The simulated member and the eval judge stay fixed, so a change in the results comes from the
assistant's model. The scripts are in `scripts/` in this skill's folder:

| File                  | What it does                                                              |
|-----------------------|---------------------------------------------------------------------------|
| `scripts/sweep.py`    | The runner: build, start the server, run the scenarios, read Langfuse     |
| `scripts/rows.py`     | Turns each eval report and its Langfuse data into result rows             |
| `scripts/langfuse.py` | A small client of the Langfuse API                                        |
| `sweep.example.yml`   | The settings for this assistant, with public models only                  |

Below, `SKILL_DIR` is this skill's folder and `PY` is the Python of the environment that has `rasa`.
Run every command from the repository root.

## 1. Check the project

Stop and say what is missing if a check fails:

1. `PY -c "import rasa, mcp, ruamel.yaml, langfuse"` works. `requirements.txt` installs the `langfuse`
   package with Rasa Pro's `monitoring` extra. Without it, Rasa sends no traces.
2. `.mcp.json` names a `rasa-tools` server. If not, run `rasa tools init`. The sweep runs the
   scenarios through that server.
3. `.env` holds `OPENAI_API_KEY`, the key of each other provider in the configurations (for example
   `ANTHROPIC_API_KEY`), and the Langfuse keys: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and,
   for a Langfuse other than Langfuse Cloud, `LANGFUSE_HOST` (the sweep also accepts
   `LANGFUSE_BASE_URL`). `.env.example` lists these names. The sweep reads the turns, the
   latency and the model settings from Langfuse. It reads the tokens and the cost of each
   conversation from rasa's token store (`/conversations/<id>/engine_tokens`, which it turns on with
   `RASA_FEATURE_FLAG_SIM_EVAL_EXTENDED` for its own server), because rasa-pro 3.23 traces do not split
   the cached tokens out of the prompt. A row with `token_source: langfuse` had no figures in the store.
   For Claude models, `ANTHROPIC_BASE_URL` and `ANTHROPIC_API_BASE` may be set to the normal Anthropic
   address: the sweep empties them for its own processes, because rasa-pro 3.23.0 asks for no prompt
   cache when one of them has a value. The address of a gateway stays, and rasa-pro then asks for no cache.
4. `integrations.yml` sends traces to Langfuse. The committed file has no `tracing:` block. Add this
   block for the sweep, and do not commit it:

   ```yaml
   tracing:
     - type: langfuse
       public_key: ${LANGFUSE_PUBLIC_KEY}
       private_key: ${LANGFUSE_SECRET_KEY}
       host: https://cloud.langfuse.com
   ```

   Write the URL of your Langfuse in `host`, the same one as in `.env`. It must be a plain URL: rasa-pro
   3.23 refuses a `${NAME}` reference there.

5. The sweep's port is free: `lsof -nP -iTCP:<port> -sTCP:LISTEN`. The sweep starts and stops its own
   server. Do not stop a server that another person started: ask them.

## 2. Set up the sweep

Copy `SKILL_DIR/sweep.example.yml` to `eval/sweep/sweep.yml`, or to a folder outside the repository
(then pass `--config <path>` to every command). Change it with the person:

- `configs`: one entry per configuration. The first entry is the committed setup of
  `integrations.yml`. Use only keys that Mantle's model entry accepts for that provider. A configuration
  that changes `provider` does not get the `api_key`, `api_base`, `api_version` or `deployment` of
  `integrations.yml`: give the ones it needs. For your own server, use `provider: self-hosted`. With
  `provider: openai` and an `api_base`, that server receives the OpenAI key, also without `api_key`.
- `port`: a free port. Left out, the sweep uses 5005.
- `models`: keep the simulator and the eval judge equal to `eval/conftest.yml`, unless the person
  asks for other models. Leave out `completion_judge`: this project's rasa-pro (3.23.0) has no completion
  judge. The sweep refuses the key.

Never edit `integrations.yml` or `eval/conftest.yml` for a configuration. The sweep changes them while
it runs and restores them byte for byte when it ends.

## 3. Dry run

```bash
PY SKILL_DIR/scripts/sweep.py --project . --dry-run
```

Add `--only <ids>` when the person named configurations. Show the plan: the model entry of each
configuration, the number of runs and the time estimate. The model entry shows the name of the key
variable, never its value: check that each key goes to the right server. Get a yes before the real run. Each
configuration trains a build if needed and calls the LLM providers, which costs money.

## 4. Run

Run the same command without `--dry-run`, in the background, with its output in a log file. Watch the
log for `starting the agent`, `passed`, `STOPPING`, `failed`, `Traceback` and `restored`, and report
each configuration's result when it lands.

- `STOPPING, settings mismatch`: the model calls in Langfuse did not match the configuration. Read
  that configuration's `langfuse.json` in the sweep folder before you trust or drop it. rasa-pro 3.23
  traces carry the model name but no temperature, reasoning effort, thinking or service tier. The
  sweep does not check a setting that the traces do not carry, and names it in the run's `notes`.
- `failed: ...`: that configuration could not run. The others continue.
- To stop the sweep, send SIGINT, not SIGKILL. The sweep then stops its server and restores
  `integrations.yml` and `eval/conftest.yml`. Check both against `integrations.yml.orig` and
  `conftest.yml.orig` in the sweep folder.
- To run configurations again, remove their ids from `state.json` (and their rows from `runs.json`
  and `scenarios.json`), then run with `--resume <sweep folder>`. Never edit figures in those files.

## 5. Report

When the log says `restored`, read `report.md` and `runs.json` in the sweep folder. Give the person,
per configuration: the average number of scenarios passed, the cost per run, the seconds per turn,
and what failed and why (the `notes` of each row). Compare averages, and say how many runs each
average covers. A model that has no list price, for example a self-hosted model, shows a cost of 0, with a note.
Compare the price per hour of its host instead. `output_tokens` from rasa's token store include the reasoning tokens.

For a dashboard with written findings, use the `mantle-eval-sweep-publish` skill on the sweep folder.

Then check that `git status` shows `integrations.yml` and `eval/conftest.yml` as they were before the
sweep, apart from the `tracing:` block that you added in step 1.

## Warning

The results stay local. `results_dir` is `eval/results/sweep/`, which `.gitignore` covers, and the
eval transcripts go to `eval/results/<timestamp>/`. Never commit a result file, and never copy a
result figure into a tracked file, a commit message or a pull request.
