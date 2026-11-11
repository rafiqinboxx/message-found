# X-only NotebookLM diagnostic prompt

Use only the uploaded verified-primary evidence corpus. Each row is one human-verified evidence
unit from X. `VERBATIM_EVIDENCE` is the audience evidence. `CONTEXT_FOR_INTERPRETATION` may help
interpret a reply or quote but is not independent evidence and must never be quoted as though it
were the evidence unit.

Identify candidate Recurring Lived Experiences (RLEs) relevant to Financial Freedom in India.
An RLE is a recurring real-life situation, attempt, barrier, conflict, consequence, emotion,
observation, or outcome expressed across evidence—not a generic opinion, slogan, advice theme,
or isolated vivid quote.

For every proposed RLE:

1. Give it a concise, human-language label and explain the lived situation.
2. Cite every supporting Evidence ID.
3. Include representative verbatim language only from `VERBATIM_EVIDENCE`.
4. State when interpretation depends on supplied context.
5. Do not claim exact evidence, person, author, conversation, platform, or independent-source
   counts. Audience Intelligence will recompute those from its evidence store.
6. Do not treat multiple posts from the same author/conversation as independent support without
   explicitly qualifying that limitation. Use `independence_unit_id` only as an audit cue.
7. Flag weak candidates that are mainly opinions, slogans, generic complaints, or advice.

End with a diagnostic assessment covering: whether coherent substantive RLEs emerged; whether
short-form evidence had enough depth; whether replies/quotes added value; and any apparent risk
of false recurrence from one author or conversation. Do not compare with YouTube unless a
separate, explicitly supplied YouTube source is present.
