---
name: mantle-eval-sweep-publish
description: Turn the results of a mantle-eval-sweep run into a dashboard with written findings that are checked against the data. Makes one local HTML file that opens in any browser and, only when the person asks for it, a private claude.ai page of the same file. Use after the mantle-eval-sweep skill finishes, or when asked for a dashboard or report of an eval sweep.
argument-hint: "[sweep folder, e.g. eval/results/sweep/2026-01-31_10-00-00]"
---

# Dashboard of an eval sweep

The input is a sweep folder of the `mantle-eval-sweep` skill, with `runs.json`, `scenarios.json` and `state.json`.
With no folder given, use the newest one in the `results_dir` of the sweep settings (`eval/results/sweep/` in the
example). The output, `findings.json` and `dashboard.html`, goes in the same folder.

Below, `SKILL_DIR` is this skill's folder. The script needs Python 3.9 or later and no packages. Nothing leaves the
machine in steps 1 to 3.

## 1. Read the figures

```bash
python SKILL_DIR/scripts/build_dashboard.py <sweep folder> --figures
```

This prints the averages of each configuration, the scenarios that did not pass in every run, and the
configurations that have no runs. Read the `notes` in `runs.json` for the reasons of the failures. Wait until the
sweep is complete: a dashboard of a running sweep shows only the configurations that finished.

## 2. Write the findings

Write `findings.json` in the sweep folder: a JSON array of `{id, section, order, heading, body, config}`.

| Section       | Rows                  | What it holds                                                                           |
|---------------|-----------------------|-----------------------------------------------------------------------------------------|
| `headline`    | 1                     | Where the sweep landed, in a short heading and paragraph                                |
| `takeaway`    | 3 to 6                | The conclusions that a reader needs most. Set `config` when it recommends one           |
| `config_note` | 1 per configuration   | What stood out in its runs, in one sentence. Set `config`, leave `heading` empty        |
| `next_step`   | 1 to 3                | What to do next                                                                         |
| `method`      | 1 or more             | The caveats: runs per configuration, failed configurations, settings that the sweep could not check, the source of the cost |

Write each result figure as a reference, not as a number. The script fills it in from the data:

| Reference                                     | Result                                                       |
|-----------------------------------------------|--------------------------------------------------------------|
| `{{c01.cost_usd}}`                            | An average of configuration `c01`, any name that `--figures` prints |
| `{{c01.config_name}}`                         | Also `model`, `runs` and `scenarios`                         |
| `{{c01.runs_passed - c02.runs_passed}}`       | The size of the difference, without a sign                   |
| `{{c02.cost_usd / c01.cost_usd}}`             | The ratio, for example `2.5×`                                |
| `{{c01.scenario.benefit_code}}`               | The runs passed of one scenario, for example `1 of 2`        |
| `{{sweep.configs}}`, `{{sweep.runs}}`         | The number of configurations and runs with results           |

Use the full configuration id. The script checks figures, not words: check each "cheaper", "faster" and "most" against
the output of step 1. With one or two runs per configuration, a small difference can be noise, so say how many runs
an average covers. A configuration without a list price has no cost: compare the price of its host, not 0.

## 3. Build the page

```bash
python SKILL_DIR/scripts/build_dashboard.py <sweep folder>
```

The script stops on an unknown reference, a missing section or a configuration without a note. Fix `findings.json`
and run it again. It also lists the numbers that you typed by hand: check each one, or make it a reference. Never edit
the figures in `runs.json`, `scenarios.json` or `dashboard.html`.

Open `dashboard.html` in a browser and look at both tabs. The file is complete in itself and loads nothing from the
internet. To share it, send the file.

## 4. Optional: a private claude.ai page

Do this only when the person asks for it. It sends the results to claude.ai: the figures, the model names and the notes
on failed scenarios. Say so, and get a yes before the first publish of each sweep.

1. Publish `dashboard.html` as `index.html` of a new artifact, with the title "<name>: eval sweep". Use the artifact
   tool of the session, and publish from the file. If the session has no artifact tool, say so and stop: the local
   file is the dashboard.
2. Write the link in `dashboard_link.txt` in the sweep folder. When that file exists, publish a new version of that
   artifact instead of a new one.
3. Give the person the link. The page starts private to its owner, who can share it on claude.ai.

## Warning

The results stay out of the repository. `eval/results/` is in `.gitignore`. Never commit `findings.json` or
`dashboard.html`, and never copy a result figure into a tracked file, a commit message or a pull request.
