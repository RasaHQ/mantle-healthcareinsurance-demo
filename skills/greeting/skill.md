---
name: Greeting
description: The member only says hello, without a question or a request.
---

:::ordered_block id=sequence
steps:
  - id: send_hello

    utter: utter_hello
    next: await_member

  - id: await_member

    execute_tool: listen
    next: END

:::
