---
name: Conversation Start
description: "Session start - runs initialize_conversation, which greets and qualifies the person."
---

:::ordered_block id=sequence
name: builtin_session_start
steps:
  - id: qualify_caller

    call: initialize_conversation
    next: after_opener

  # The offer comes only after the visitor answered the plan question in this run. A signed-in
  # member was asked nothing: wait for the first question. The wait is here and not in the opener,
  # so this block ends in the greeting turn. A block that ends in silence on the member's next
  # message ends that turn too, and the message gets no reply.
  - id: after_opener

    noop: true
    next:
      - if: "memory.initialize_conversation.plan_reply"
        then: send_offer_can_i_help

      - else: await_member

  - id: send_offer_can_i_help

    utter: utter_offer_help
    next: await_member

  - id: await_member

    execute_tool: listen
    next: END

:::
