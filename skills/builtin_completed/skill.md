---
name: Topic Wrap-up
description: "The wrap-up after a skill - asks whether the member needs more help, then the satisfaction question."

# Block-only tools: the gate is open only while the block runs them.
tool_constraints:
  - detect_unhandled_message:
      requires: "memory.builtin_completed.tool_gate_open"
  - forget_pending_request:
      requires: "memory.builtin_completed.tool_gate_open"
---

:::ordered_block id=sequence
name: builtin_completed
steps:
  # No wrap-up after a transfer or after the end of the chat.
  - id: already_over

    noop: true
    next:
      - if: "memory.project.handoff_to_agent or memory.project.chat_ended"
        then: await_member

      - else: unlock_verify

  - id: await_member

    execute_tool: listen
    next: END

  # A block that ends with listen ends the turn before the wrap-up asks. The wrap-up then starts at
  # the member's next message, which is a new request: skip the question, and the model routes it.
  - id: unlock_verify

    set_memory:
      tool_gate_open: true
    next: inspect

  - id: inspect

    execute_tool: detect_unhandled_message
    next: wipe

  # The parked skill has run: its request leaves project memory.
  - id: wipe

    execute_tool: forget_pending_request
    next: relock_verify

  - id: relock_verify

    set_memory:
      tool_gate_open: false
    next:
      - if: "memory.builtin_completed.unhandled_message"
        then: route_request

      - else: prompt_proceed

  # A step for the model, not END: a block that ends in silence ends the turn without a reply.
  - id: route_request

    instructions: >
      The member's message is a new request. Start the skill that covers it.
    next: END

  - id: prompt_proceed

    collect: wants_to_continue
    utterance: utter_ask_wants_to_continue
    description: >
      Does the member want help with something else? When they name a task, set this to true and
      start the skill of that task.
    next:
      - if: "memory.builtin_completed.wants_to_continue"
        then: extra_help

      - else: go_satisfaction

  - id: extra_help

    instructions: >
      Ask what the member needs help with. When they name a task, start the skill of that task.
  - id: go_satisfaction

    link: builtin_customer_satisfaction
:::
