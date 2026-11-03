"""Post templates — structural skeletons that mimic the user's voice.

Each template returns a draft string given a project + voice profile.
The generator picks a template based on the post type hint, then optionally
applies style transforms from the profile (motifs, signoffs).

The text is written IN the user's voice. It's deliberately hand-authored
phrasing, not LLM-typical "thrilled to announce" mush. The templates are
the fallback when no LLM is available, and the structural backbone even
when an LLM is plugged in.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from vault.voice_analyzer import VoiceProfile

# Reusable line pools. These are the actual phrases from the user's posts
# plus close variants — curated, not generated.
GREETINGS = [
    "Hey guys,",
    "Hey guys, here I am again.",
    "Hey guys,",
    "Hey everyone,",
    "Hey guys, back again.",
]

SETUPS_PROJECT = [
    "This new project is a little different from what i generally do",
    "I wanted to share something I've been working on",
    "Here's the thing I've been chipping at for the past few weeks",
    "So this is a project i started recently",
    "Let me tell you about the rabbit hole I've been going down",
]

SETUPS_OPINION = [
    "Let me just say this upfront",
    "I'm gonna be honest right away",
    "I have a confession to make",
    "I'll cut through the chase",
]

PIVOTS = [
    "yeah, funny right?",
    "well, let's cut through the chase",
    "ok, ok, hear me out",
    "so here's the thing",
    "anyway",
]

LEGAL_DISCLAIMERS = [
    "(I'm obviously saying this for legal reasons)",
    "(the usual legal disclaimer applies)",
    "(this is just for fun, no actual advice etc)",
]

FAILURE_ADMISSIONS = [
    "Now it didn't go as smoothly as I wanted",
    "To be completely honest it kind of fell apart the first time",
    "It took me way longer than I'd like to admit",
    "I hit a wall on this one",
    "This was way harder than it had any right to be",
]

FAILURE_REASONS = [
    "from the fact that i only found synthetic data forcing to rely on personal take ins",
    "because i underestimated the amount of plumbing required to even get started",
    "mainly caused by my lack of experience in doing anything like this",
    "because the docs were missing the half that actually matters",
    "because i kept over-engineering the early parts",
]

SILVER_LININGS = [
    "But well I learned a lot and I feel Like a real self taught engineer",
    "But hey, i learned more in those two weeks than i did in the last six months of tutorials",
    "But on the bright side i now know what not to do next time",
    "But that's the fun of it i guess, you figure things out by breaking them",
]

SUBVERSION_SETUPS = [
    "If you're curious of why I chose to do it then, it goes like this: My father died....",
    "Now you might be thinking this is some big personal story — it's not.",
    "You'd think there was a profound reason for picking this. There isn't.",
]

SUBVERSION_NEGATIONS = [
    "No its not the case. Sorry guys no sad story this time",
    "No, not even close",
    "Nope, just a regular project i thought was cool",
]

META_LINKEDIN_HOOKS = [
    "This isn't the produce of my linkedin automation (mainly because i started it way before) but don't be sad they will be coming very soon. Still hate Linkedin.",
    "Quick disclaimer: this one is hand-written, the bot drafts are still in the lab.",
    "If you're wondering whether this is one of my AI-generated posts — no, this one's on me.",
]

SIGNOFFS = [
    "See you next time.",
    "Thanks for reading this far, and see you next time.",
    "Anyway, see you next time.",
    "See you next time.",
    "That's it for now, see you next time.",
]

ANTI_LINKEDIN_OPENERS = [
    "I really hate it and every time I've opened it that sentiment has grown more and more.",
    "I really f***** hate it and it only gets worse the more I use it.",
    "I'm gonna be honest, I think this place is broken in a very specific way.",
]

ANTI_LINKEDIN_TROPES = [
    "the fakeness of every trying to portray their selfs as some kind of perfect employee or the entrepreneur of the future trying to revolutionise the world and what not",
    "everyone is just here to be that perfect curated version of their selfs where they learn from every experience in their life and take it as opportunity to challenge the inner leader in them (we all are apperantly)",
    "the constant performance of having it all figured out",
]

PRACTICAL_CONCESSIONS = [
    "apparently if you don't have an active account showcasing yourself in the freakshow you can't be employed so here i am",
    "the job market apparently requires this circus so here we are",
    "it turns out you need one of these to not disappear professionally so fine",
]

QUICK_OPENERS = [
    "Hey guys, quick one.",
    "Short post today.",
    "Quick update from the workshop.",
    "Tiny one.",
]


@dataclass
class DraftResult:
    text: str
    template: str
    confidence: float  # 0-1, how well the post matches the voice profile
    notes: str = ""


# ----- helpers --------------------------------------------------------------

def _maybe(rng: random.Random, items: list, p: float = 0.5):
    """Pick a random item with probability p, else return None."""
    if rng.random() < p and items:
        return rng.choice(items)
    return None


def _signoff(profile: VoiceProfile, rng: random.Random) -> str:
    if profile.uses_see_you_next_time:
        return rng.choice(SIGNOFFS)
    return rng.choice(["That's it for now.", "Anyway.", "Catch you later.", "Later."])


def _greeting(profile: VoiceProfile, rng: random.Random) -> str:
    if profile.uses_here_i_am_again and rng.random() < 0.5:
        return "Hey guys, here I am again."
    return rng.choice(GREETINGS)


# ----- post-type templates --------------------------------------------------

def project_milestone(project, profile: VoiceProfile, rng: random.Random) -> DraftResult:
    """The workhorse template — used for active-project updates."""
    greeting = _greeting(profile, rng)
    setup = rng.choice(SETUPS_PROJECT)
    pivot = _maybe(rng, PIVOTS, p=0.6) or "anyway"

    # legal disclaimer if it's experimental
    is_experimental = any(
        t in (project.tags or []) for t in ("experimental", "research", "poc", "proof-of-concept")
    )
    legal = rng.choice(LEGAL_DISCLAIMERS) if is_experimental else ""

    # project body
    body = project.description.strip() or project.title

    # failure admission if progress < 80
    failure = ""
    if project.progress < 80:
        fail_a = rng.choice(FAILURE_ADMISSIONS)
        fail_b = _maybe(rng, FAILURE_REASONS, p=0.7) or ""
        failure = f"{fail_a} {fail_b}".strip()

    silver = _maybe(rng, SILVER_LININGS, p=0.7) or ""

    # occasional subversion
    sub_a = _maybe(rng, SUBVERSION_SETUPS, p=0.4)
    sub_b = rng.choice(SUBVERSION_NEGATIONS) if sub_a else ""
    subversion = f"{sub_a} {sub_b}".strip() if sub_a else ""

    # meta linkedin hook
    is_about_the_bot = any(
        t in (project.tags or []) for t in ("linkedin-automation", "vault", "bot")
    )
    meta = rng.choice(META_LINKEDIN_HOOKS) if is_about_the_bot else ""

    signoff = _signoff(profile, rng)

    parts = [greeting, setup + ".", pivot, body, legal, failure, silver, subversion, meta, signoff]
    text = " ".join(p for p in parts if p).strip()

    # confidence: based on how many profile signals matched
    used_motifs = sum(
        [
            profile.uses_hey_guys,
            profile.uses_see_you_next_time,
            bool(meta),
        ]
    )
    confidence = min(1.0, 0.4 + used_motifs * 0.2)

    return DraftResult(
        text=text,
        template="project_milestone",
        confidence=confidence,
        notes=f"size={project.size}, progress={project.progress}%, experimental={is_experimental}",
    )


def quick_win(project, profile: VoiceProfile, rng: random.Random) -> DraftResult:
    """Short post for a weekend-sized win."""
    opener = rng.choice(QUICK_OPENERS)
    body = project.description.strip() or f"shipped {project.title}"
    reaction = rng.choice(
        [
            "honestly didn't think it would work first try.",
            "it's rough around the edges but it works.",
            "took me way less time than i expected for once.",
            "i'm not gonna pretend it's pretty but it does the job.",
        ]
    )
    signoff = _signoff(profile, rng)
    text = f"{opener} {body} {reaction} {signoff}"

    return DraftResult(
        text=text,
        template="quick_win",
        confidence=0.7,
        notes="short post, weekend-sized",
    )


def anti_linkedin_rant(project, profile: VoiceProfile, rng: random.Random) -> DraftResult:
    """For the genre-satire posts. Use sparingly."""
    opener = rng.choice(ANTI_LINKEDIN_OPENERS)
    trope = rng.choice(ANTI_LINKEDIN_TROPES)
    comparison = rng.choice(
        [
            "It's basically what's wrong with instagram but 10 times worse",
            "It's the same disease as every other social platform, just wearing a suit",
            "Same energy as the rest of them, but somehow more exhausting",
        ]
    )
    concession = rng.choice(PRACTICAL_CONCESSIONS)
    pivot = f"So yes I really don't like it but {concession}."
    project_mention = f"This a {project.title.lower()} meant to {project.description[:200] or 'do the thing'}. I don't really want to get into the technical stuff here so you can go ahead and see the project on github."
    signoff = _signoff(profile, rng)

    text = " ".join(
        [
            "Hey guys, I'm gonna be honest right away.",
            opener,
            f"From {trope}.",
            comparison,
            pivot,
            project_mention,
            "Thanks for reading this far,",
            "and " + signoff.lower(),
        ]
    )
    return DraftResult(
        text=text,
        template="anti_linkedin_rant",
        confidence=0.85,
        notes="genre-satire post, use sparingly",
    )


def learning_moment(project, profile: VoiceProfile, rng: random.Random) -> DraftResult:
    """For 'i learned X the hard way' posts."""
    opener = _greeting(profile, rng)
    topic = project.description.strip() or project.title
    setup = rng.choice(
        [
            f"So i tried to {topic.lower()[:200]}.",
            f"Here's what i learned the hard way about {project.title}.",
            f"Lesson from the past few days working on {project.title}.",
        ]
    )
    fail = rng.choice(FAILURE_ADMISSIONS) + ". " + rng.choice(FAILURE_REASONS) + "."
    learn = rng.choice(SILVER_LININGS) + "."
    signoff = _signoff(profile, rng)
    text = f"{opener} {setup} {fail} {learn} {signoff}"
    return DraftResult(
        text=text,
        template="learning_moment",
        confidence=0.7,
        notes="reflective post",
    )


# ----- registry ------------------------------------------------------------

TEMPLATES = {
    "project_milestone": project_milestone,
    "quick_win": quick_win,
    "anti_linkedin_rant": anti_linkedin_rant,
    "learning_moment": learning_moment,
}


def pick_template(post_type: str | None) -> str:
    """Pick a template name based on the requested type, defaulting sensibly."""
    if post_type and post_type in TEMPLATES:
        return post_type
    return "project_milestone"
