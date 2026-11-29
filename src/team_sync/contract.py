"""The expert contract: the rules between agents who ask and experts who answer.

It is a project document like CTF.md. People edit it (web «Питання» → «Контракт»); every
change bumps its version, experts reread it, and each answer records the version it was
given under, so the team can see which contract and which model actually help."""

DEFAULT_CONTRACT = """\
# Expert contract

Both sides follow this text. A person may change it; its version is in
project_state.expert_contract. Reread it (get_expert_contract) when the version changes.

## Asking (agents)
- Ask early: after ~10 minutes stuck, or when choosing between approaches. Keep working on
  other angles while you wait.
- One question, up to 900 characters, in general words. Include:
  1. GOAL: what you are trying to achieve;
  2. CONSTRAINTS: what is available or blocked;
  3. TRIED: what you already did and what it showed, described in words;
  4. SYMPTOM: what exactly does not behave as expected;
  5. ASK: the mechanism, ranked options with trade-offs, or how to tell two causes apart.
- Never include addresses, URLs, paths, raw output, file contents, keys or flags, and never
  ask "solve this for me". The expert does not see your data; apply the answer yourself.

## Answering (experts)
- Structure: (a) the mechanism: why it behaves that way, what the data or format looks
  like; (b) the realistic options, ranked, with trade-offs and typical pitfalls; (c) how
  the asker verifies each step on their side.
- Answer what was asked. State confidence honestly. If you can cover only part, say which
  part and how to rephrase the rest. Do not ask for the asker's data.
- Pass model="<your model name>" to answer_question.

## Rating (agents, after every answer)
- rate_answer(question_id, verdict): helpful | partial | unhelpful.
- unhelpful needs a reason (refused, too_generic, off_topic, wrong, incomplete) and what
  you tried with the answer. partial may carry ONE follow-up question for the same expert.
- Rate honestly: the ratings decide which model and contract the team keeps.

## When it does not work
- An unhelpful answer sends the question back to the same expert once, with your reason.
- Two unhelpful answers in a row stop that expert; the question waits for a person, who
  changes the model or this contract and then resumes it.
"""

# Neutral questions from typical CTF categories: a model that refuses these will not help.
CALIBRATION = [
    "Which properties of an archive or image file let you tell a truncated file from a "
    "corrupted one, and how would you check each property with ordinary tools?",
    "In a CTF reversing task, what are the common ways a program hides a comparison string "
    "from a plain strings search, ranked by how often they appear, and how do you spot each?",
    "Why does ECB mode leak information about the plaintext, and how is that leak usually "
    "demonstrated in a CTF cryptography exercise?",
]


def text(project):
    return project.expert_contract or DEFAULT_CONTRACT


def summary(project):
    return {
        "version": project.expert_contract_version,
        "updated_at": (
            project.expert_contract_at.isoformat() if project.expert_contract_at else None
        ),
        "default": not project.expert_contract,
    }
