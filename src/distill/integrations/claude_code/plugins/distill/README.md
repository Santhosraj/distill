# distill for Claude Code

Connects Claude Code to your organization's **distill** knowledge factory, a server your
organization runs itself.

- **Tools:** `ask`, `search_knowledge`, `get_unit`, `get_brief`, `list_topics`,
  `browse_topic`, `find_experts`, `whats_new` and `flag_knowledge`. They answer from curated
  knowledge with citations, limited to what your key may read.
- **Session start:** a short summary of the knowledge (most-used items, topics, open questions)
  is loaded into every session.
- **Skill (`org-knowledge`):** tells Claude when to check the knowledge and when to report
  something wrong or missing.
- **Session end (optional):** the finished session is sent to the factory, where its curator
  looks for corrections you made.

## Setup

The plugin asks for two things: the factory's **URL** and your **API key**. You get the key
from the factory's *Connect an agent* page, or from whoever runs it. The fastest route is:

    distill-agent connect claude-code --url https://distill.example.com --key dk_... --install

To change the settings later, run `claude plugin configure distill@distill`.

## Privacy

- **Your key** is stored in your system's secure credential store. It is sent only to the
  factory URL you configured.
- **Your questions and tool calls** go to that factory. It logs them with your key's name, so
  people can see what agents use and what goes unanswered.
- **Finished sessions** are sent to the factory unless you turn *Send finished sessions to the
  curator* off. You can also limit sending to particular folders.
  - The factory removes secrets from transcripts.
  - It never shows a raw transcript to anyone.
  - Anything it learns from a transcript waits for a human reviewer before anyone can read it.

Nothing goes anywhere else. Ask whoever runs your factory how long it keeps data.
