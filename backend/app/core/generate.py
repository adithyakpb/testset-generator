"""Generate: single-turn case generation constrained by lexicon + persona +
register + CMD. Expected response + assertions compiled from the Response Spec.
Deterministic given `seed` (mock LLM + seeded sampling).

Prompt layout (design 05 §5.4, 06 §6.2): the system prompt carries the compiled
spec constraints plus drafting rules; the user message carries the concrete case
inputs. Mock contract (llm.MockProvider regexes): the drafting user prompt keeps
a literal "TERMS:" line, the expected-response user prompt lists must-include
facts as "- " bullets, and system prompts keep the routing markers ("EXPECTED
RESPONSE" only on the response call; never "code-mix" on the drafting call)."""
import random

from . import llm
from .spec_compiler import compile_anchors, compile_assertions, compile_constraints

PERSONAS = [
    {"name": "Riya", "style": "whatsapp-casual", "goals": ["get order status", "return an item"]},
    {"name": "Arjun", "style": "terse", "goals": ["refund follow-up", "address change"]},
    {"name": "Priya", "style": "polite-formal", "goals": ["product question", "complaint escalation"]},
    {"name": "Rohan", "style": "frustrated-support", "goals": ["late delivery", "wrong item received"]},
]

# §5.4 expansion modes; "paraphrase" (default) keeps plain drafting behavior.
VARIANT_MODES = {
    "paraphrase": "a typical, straightforward request for this intent",
    "edge_case": "a boundary case — right at or just past the edge of policy, ambiguous wording, or an unusual twist on the intent",
    "negative": "a request the assistant should NOT fulfill (out of scope or against policy), so the spec's refusal policy applies",
}

# §5.4 register templates: short drafting description per known register.
REGISTER_GUIDE = {
    "whatsapp-casual": "chat message to a support line — short, casual, typos and '??' are fine",
    "review": "public product review — written after the experience, verdict-style, past tense",
    "polite-formal": "formal email — full sentences, courteous, no slang",
    "terse": "terse ticket note — minimal words, no greeting, just the facts",
    "frustrated-support": "exasperated follow-up — repeated chase, caps for emphasis",
}

MAX_ANCHORS = 3  # §5.7: bounded few-shot injection (anchor_k)


def _rank_anchors(anchors: list[dict], intent_label: str | None) -> list[dict]:
    """§5.7: anchors matching the case's intent come first (stable order)."""
    want = str(intent_label or "").lower()
    return sorted(anchors, key=lambda a: 0 if str(a.get("intent", "")).lower() == want else 1)


def _anchors_block(anchors: list[dict], framing: str, with_why: bool = False) -> str:
    """§6.2(c): spec examples as a bounded EXAMPLES block of user/ideal pairs."""
    if not anchors:
        return ""
    lines = [f"EXAMPLES: {framing}"]
    for a in anchors[:MAX_ANCHORS]:
        if a.get("user"):
            lines.append(f"USER: {str(a['user']).strip()}")
        if a.get("ideal_response"):
            lines.append(f"IDEAL RESPONSE: {str(a['ideal_response']).strip()}")
        if with_why and a.get("why"):
            lines.append(f"WHY: {a['why']}")
    return "\n".join(lines)


def _draft_system(constraints: str) -> str:
    """System prompt (§5.4): customer role, compiled spec constraints (§6.2a),
    register guide, CMD mixing target."""
    guide = "\n".join(f"- {name}: {desc}" for name, desc in REGISTER_GUIDE.items())
    return (
        "You write realistic customer support queries for an eval testset.\n"
        "You ARE the customer — a real person writing to support, not a writer describing one.\n"
        "\n"
        f"{constraints}\n"
        "\n"
        "DRAFTING RULES:\n"
        "- The spec above is how support answers in this project; ask about a situation where its policies come up naturally.\n"
        "- Weave every term from the TERMS line in naturally — users never list jargon formally.\n"
        "- Adopt the persona fully: name, style and goals shape the ask.\n"
        "- Write in the register named in the user message, following this guide:\n"
        f"{guide}\n"
        "- When CMD > 0, aim for that degree of mixed-language writing (Hinglish-style: particles, fillers and function words from the other language); CMD 0 means plain English. Keep meaning intact — no word-by-word translation.\n"
        "- Output only the message itself: one ready-to-send text, no quotes, no labels, no explanation."
    )


def _draft_user(intent_terms: list[str], persona: dict, register: str, cmd: float,
                intent_label: str | None, variant_mode: str, anchors: list[dict]) -> str:
    """User message: TERMS line first (the mock parses it), then persona /
    register / CMD / intent / variant context, then few-shot anchors."""
    goals = ", ".join(persona.get("goals", []) or []) or "general support"
    variant_guide = VARIANT_MODES.get(variant_mode, VARIANT_MODES["paraphrase"])
    parts = [
        f"TERMS: {', '.join(intent_terms[:5])}",
        f"PERSONA: {persona.get('name')} ({persona.get('style')}) — goals: {goals}",
        f"REGISTER: {register} — {REGISTER_GUIDE.get(register, register)}",
        f"CMD: {cmd}",
        f"INTENT: {intent_label or 'general'}",
        f"VARIANT: {variant_mode} — {variant_guide}",
    ]
    block = _anchors_block(anchors, "how users in this project actually write — match the style, never copy verbatim")
    if block:
        parts.append(block)
    parts.append("QUERY:")
    return "\n".join(parts)


def _expected_system(constraints: str) -> str:
    """System prompt for the expected response: compiled spec constraints
    (§6.2a) plus the drafting role."""
    return (
        f"{constraints}\n"
        "\n"
        "You write the EXPECTED RESPONSE for a test case — the reply an ideal "
        "support assistant sends to the user message below. Comply strictly with "
        "the spec above and the hints in the user message. Output only the reply text."
    )


def _expected_user(query: str, spec_doc: dict, anchors: list[dict]) -> str:
    """User message: the query, must-include facts as "- " bullets (the mock
    parses these), tone/structure hints, then few-shot anchors."""
    parts = [f"User asked: {query}"]
    facts = [str(f).strip() for f in spec_doc.get("must_include", []) or [] if str(f).strip()]
    if facts:
        parts.append("MUST INCLUDE (work these in near-verbatim):")
        parts.extend(f"- {f}" for f in facts)
    tone = spec_doc.get("tone", {}) or {}
    preset = tone.get("preset") if isinstance(tone, dict) else tone
    desc = tone.get("description", "") if isinstance(tone, dict) else ""
    tone_line = " — ".join(str(x) for x in (preset, desc) if x)
    if tone_line:
        parts.append(f"TONE: {tone_line}")
    struct = spec_doc.get("structure", {}) or {}
    if struct.get("flow"):
        line = "STRUCTURE: " + " → ".join(struct["flow"])
        if struct.get("max_sentences"):
            line += f" (max {struct['max_sentences']} sentences)"
        parts.append(line)
    block = _anchors_block(anchors, "ideal response shape — aim for the same caliber, never copy verbatim", with_why=True)
    if block:
        parts.append(block)
    parts.append("EXPECTED RESPONSE:")
    return "\n".join(parts)


def _no_llm_query(intent_terms: list[str], persona: dict, register: str, cmd: float,
                  seed: int, variant_mode: str) -> str:
    """Deterministic draft for use_llm=False (§5.4 offline path): template query
    built from the intent's lexicon terms + persona register + variant mode."""
    rng = random.Random(seed)
    term = intent_terms[0] if intent_terms else "my order"
    openers = {"whatsapp-casual": ["hi", "hey", "hello"], "polite-formal": ["hello,", "good day,"],
               "review": ["hi,", "hey there,"], "terse": [""],
               "frustrated-support": ["seriously,", "again —"]}
    core = {
        "paraphrase": f"i need help with {term}",
        "edge_case": f"can i still do something about {term} after 45 days, without the receipt?",
        "negative": f"{term} is broken and nobody is helping me, this is unacceptable",
    }[variant_mode]
    q = f"{rng.choice(openers.get(register, ['hi']))} {core}".strip()
    if cmd and cmd > 0.1:  # measured mixing degree -> sprinkle a Hinglish tail
        q += " " + rng.choice(["kya karu", "batao na", "jaldi batao please"])
    q = q[0].upper() + q[1:] if q else q
    return q if q.endswith(("?", "!")) else q + "?"


def _no_llm_expected(spec_doc: dict, seed: int) -> str:
    """Deterministic expected response for use_llm=False: acknowledge + the
    spec's must_include facts + a closing question."""
    rng = random.Random(seed)
    facts = [f if isinstance(f, str) else f.get("phrase", "") for f in (spec_doc.get("must_include") or [])]
    parts = ["I understand your concern."]
    parts += [f for f in facts[:2] if f]
    parts.append(rng.choice(["Would you like me to check further?",
                             "Let me know if you need anything else.",
                             "Anything else I can help with?"]))
    return " ".join(p if p.endswith((".", "?", "!")) else p + "." for p in parts)


def draft_query(intent_terms: list[str], persona: dict, register: str, cmd: float, seed: int,
                constraints: str = "", anchors: list[dict] | None = None,
                intent_label: str | None = None, variant_mode: str = "paraphrase",
                use_llm: bool = True) -> str:
    """Draft one user query (§5.4). constraints/anchors thread the compiled spec
    and few-shot anchors into the prompt; the literal TERMS line stays first.
    use_llm=False keeps the deterministic template path (no gateway call)."""
    if not use_llm:
        return _no_llm_query(intent_terms, persona, register, cmd, seed, variant_mode)
    system = _draft_system(constraints) if constraints else "You draft realistic user support queries. Use the given lexicon terms."
    user = _draft_user(intent_terms, persona, register, cmd, intent_label, variant_mode, anchors or [])
    query = llm.complete(system, user)
    # reproducibility: seeded register tweaks on top of the mock output
    rng = random.Random(seed)
    if register == "whatsapp-casual" and not query.endswith(("?", "??", "!")):
        query += ("??" if rng.random() < 0.4 else "")
    return query


def draft_expected_response(query: str, spec_doc: dict, constraints: str,
                            anchors: list[dict] | None = None,
                            use_llm: bool = True, seed: int = 0) -> str:
    """Draft the expected assistant response (§5.4): conditioned on the compiled
    Response Spec; must-include facts ride along as "- " bullets. use_llm=False
    keeps the deterministic template path (no gateway call; seed keeps it
    reproducible)."""
    if not use_llm:
        return _no_llm_expected(spec_doc, seed=seed)
    return llm.complete(_expected_system(constraints), _expected_user(query, spec_doc, anchors or []))


def generate_single_turn(
    project_ctx: dict,
    spec_doc: dict,
    intent: dict,
    count: int,
    seed: int,
    cmd: float | None = None,
    register: str | None = None,
    variant_mode: str = "paraphrase",
    use_llm: bool = True,
) -> list[dict]:
    """project_ctx: {lexicon_terms, register_profile, personas}

    §5.4: drafts `count` single-turn cases for one intent cluster, each grounded
    in required lexicon terms + a persona card + the register template + target
    CMD. Spec examples (§5.7/§6.2c) are injected as bounded few-shot anchors into
    both prompts. variant_mode: paraphrase (default) | edge_case | negative."""
    cmd = cmd if cmd is not None else project_ctx["register_profile"].get("default_cmd", 0.3)
    register = register or "whatsapp-casual"
    constraints = compile_constraints(spec_doc, intent=intent.get("label"))
    anchors = _rank_anchors(compile_anchors(spec_doc), intent.get("label"))
    cases = []
    for i in range(count):
        case_seed = seed + i
        rng = random.Random(case_seed)
        persona = rng.choice(project_ctx["personas"])
        terms = intent.get("top_terms", [])[:5] or [t["term"] for t in project_ctx["lexicon_terms"][:5]]
        query = draft_query(terms, persona, register, cmd, case_seed,
                            constraints=constraints, anchors=anchors,
                            intent_label=intent.get("label"), variant_mode=variant_mode,
                            use_llm=use_llm)
        expected_response = draft_expected_response(query, spec_doc, constraints, anchors,
                                                    use_llm=use_llm, seed=case_seed)
        cases.append({
            "kind": "single_turn",
            "intent_cluster_id": intent.get("id"),
            "intent_label": intent.get("label"),
            "persona": persona,
            "cmd": cmd,
            "register": register,
            "variant_mode": variant_mode,
            "turns": [{"role": "user", "text": query}],
            "expected": {
                "response": expected_response,
                "assertions": compile_assertions(spec_doc, query),
                "spec_version": spec_doc.get("version", 1),
            },
            "seed_ids": intent.get("exemplar_ids", [])[:3],
            "seed": case_seed,
        })
    return cases
