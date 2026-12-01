# Using Ask-AI Chat

The chat panel on the right of the result page lets you ask anything about
the document.

[SCREENSHOT: chat_panel.png | The Ask-AI chat panel]

## How to ask good questions

- **Be specific.** "What's the notice period?" beats "Tell me about
  termination."
- **Ask follow-ups.** Each question is answered in isolation against the
  document, so don't worry about losing context.
- **Use the suggested questions.** The "Recommended questions" section on
  the report has handy starters — click any to load it.

## Reading the answer

- The answer streams in real-time as the AI writes it.
- Page numbers appear as blue `p. 4` chips next to each factual claim.
  These tell you exactly where in the document the answer came from.
- A small **confidence badge** under the answer tells you how well the
  citations match what was retrieved:
  - **High confidence** — every cited page was in the chunks the AI saw.
  - **Medium confidence** — at least one cited page wasn't retrieved.
    Treat that part with extra care.
  - **Low confidence** — the AI couldn't cite specific pages, often because
    the document didn't actually contain the answer.

## "Deep search" toggle

The checkbox at the top of the chat panel turns on a slower, higher-quality
retrieval mode. It uses a re-ranking model that takes a couple more seconds
but tends to pick more relevant passages on hard questions. Try it if a
normal answer feels off.

## What to do when the AI says "I can't find that"

The AI is configured to refuse rather than guess. If it says it can't find
something:

1. Rephrase the question with different words ("How do I leave early?"
   vs. "What's the early termination clause?").
2. Toggle Deep search.
3. Open the original document and search there — the AI may legitimately
   not have a clear answer.
