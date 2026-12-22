---
name: Button Skipped
description: >
  Tells the user that a button they tapped can no longer be applied: the
  button is stale, or its value is not valid. Activated by the engine, not by
  routing, so no model call happens on that turn. The engine fills the
  `{button_title}` placeholder from the title the channel sent. Engine-owned by
  skill id, so it is excluded from the activate enum and routing catalogue.
---

:::ordered_block id=main
steps:
  - id: notify_skipped
    utter: utter_set_memory_button_skipped
    next: END
:::
