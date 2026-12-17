"""Rebuild the offline walkthrough from a synthetic workspace using Daymark's public verbs."""

import argparse
import runpy
from html import escape
from pathlib import Path

from daymark import Store, Tasks
from daymark.render import agenda_text, listing

PAGE = Path(__file__).resolve().parents[1] / "docs/index.html"
BEGIN = "<!-- daymark:walkthrough -->"
END = "<!-- /daymark:walkthrough -->"


def situations(store):
    """Render three real reads of the same afternoon, with the same commitments."""
    tasks = Tasks(store, "studio", actor="coordinator", timezone="UTC", now="2030-05-01T12:00:00Z")
    tasks.add("Send the print files", id="files", due="today", minutes=45, move="person")
    tasks.add("Approve the cover", id="cover", minutes=5, move="answer")
    tasks.add("Check the room list", id="room", minutes=10, move="person")
    head = store.head("studio")
    short = tasks.advise(profile="plain", settings=["time-fit.minutes=10"])
    options = [
        ("all", "Everything ready", tasks.ready(), "daymark ready", []),
        (
            "quick",
            "I have ten minutes",
            short.picks,
            "daymark advise --profile plain --set time-fit.minutes=10",
            short.notes,
        ),
        (
            "decide",
            "I can make a decision",
            tasks.ready(move="answer"),
            "daymark ready --move answer",
            [],
        ),
    ]
    assert head == store.head("studio") and tasks.profile()["version"] == 0
    out = [
        '<section aria-labelledby="situation"><h2 id="situation">What fits this afternoon?</h2>',
        ("<p>You have print files due today, a cover to approve, and a room list to check. "
        "An agent can answer each request from the same three commitments.</p>"),
        '<fieldset class="situations"><legend>Choose what to ask your agent</legend>',
    ]
    for i, (key, label, *_rest) in enumerate(options):
        out.append(
            f'<input type="radio" name="situation" id="choose-{key}"'
            f' aria-controls="result-{key}"{" checked" if i == 0 else ""}>'
            f'<label for="choose-{key}">{escape(label)}</label>'
        )
    for key, label, items, command, notes in options:
        out.append(
            f'<div class="situation-result" id="result-{key}" role="region" aria-label="{escape(label)}"><ul>'
        )
        for item in items:
            due = " · Due today" if item["deadline"] else ""
            out.append(
                f"<li>{escape(item['title'])} <span>{item['estimate_minutes']} min{due}</span></li>"
            )
        out.append("</ul>")
        for note in notes:
            names = ", ".join(tasks.get(id)["title"] for id in note.ids)
            out.append(f"<p>{escape(note.text)} {escape(names)}</p>")
        out.append(
            f"<details><summary>See the command</summary><pre><code>{escape(command)}</code></pre></details></div>"
        )
    out.extend(
        [
            "</fieldset>",
            ("<p>These choices apply to this answer. If the person asks to keep a routine, "
            "the agent can save it for a later session.</p>"),
            "</section>",
        ]
    )
    return "\n".join(out)


def tile_checks(can_make):
    """Make the finite cases inspectable without JavaScript or a running store."""
    out = ['<fieldset class="dm-tiles"><legend>Try a total with tiles of length 3 and 5</legend>']
    for n in range(5, 11):
        groups = [(n - 5 * fives) // 3 * [3] + fives * [5] for fives in range(n // 5 + 1)]
        match = next((pieces for pieces in groups if sum(pieces) == n), None)
        if bool(match) != can_make(n):
            raise ValueError("Tile illustration disagrees with the check")
        if match:
            sentence = f"{n} = " + " + ".join(str(size) for size in match)
            rows = [match]
        else:
            sentence = "7 leaves a gap. Two 3s leave 1. A single 5 leaves 2."
            rows = groups
        out.extend([
            (f'<input type="radio" name="total" id="tile-{n}" aria-describedby="result-{n}"'
             f'{" checked" if n == 7 else ""}>'),
            f'<label for="tile-{n}">{n}</label>',
            f'<div id="result-{n}" class="dm-construction"><strong>{sentence}</strong>',
        ])
        for row in rows:
            out.append('<div class="dm-units" aria-hidden="true">')
            for size in row:
                out.append(f'<span class="dm-piece-{size}">{size}</span>')
            if gap := n - sum(row):
                out.append(f'<span class="dm-gap dm-piece-{gap}">{gap}</span>')
            out.append("</div>")
        out.append("</div>")
    return "\n".join([*out, "</fieldset>"])


def shared_outcome():
    example = PAGE.parents[1] / "examples/outcome-paths.py"
    functions = runpy.run_path(str(example))
    scenes = functions["scenes"]
    out = [
        '<section aria-labelledby="paths"><h2 id="paths">When a counterexample changes the plan</h2>',
        ("<p>Two agents try to find the smallest number from which every whole number can be "
         "made by adding 3s and 5s. One starts at 5. The other checks for a gap. Follow the "
         "same proposal through three views from a simulated team.</p>"),
        tile_checks(functions["can_make"]),
    ]
    for i, (question, actor, lines) in enumerate(scenes()):
        out.extend([
            f'<details name="paths-example"{" open" if i == 0 else ""}>',
            f"<summary>{escape(question)}</summary>",
            f"<p>From <code>daymark --as {escape(actor)} guide tiles</code></p>",
            "<pre><code>" + escape("\n".join(lines)) + "</code></pre></details>",
        ])
    out.append(
        '<p>8 = 3 + 5, 9 = 3 + 3 + 3 and 10 = 5 + 5. Add 3 to get the next three totals. '
        'The gap at 7 rules out any smaller cutoff. '
        'Use <code>daymark swarm tiles</code> to divide the checks between participants.</p>'
        '<p><a href="outcome-paths.md">Coordinate the team</a> or '
        '<a href="work-exchange.md">connect your own runner</a>.</p></section>'
    )
    return "\n".join(out)


def walkthrough():
    store = Store(":memory:")
    try:
        tasks = Tasks(store, actor="editor", timezone="UTC", now="2030-05-01T12:00:00Z")
        tasks.add("Pay venue deposit", id="deposit", due="2030-05-08", move="person")
        tasks.add("Draft invitation", id="draft", plan="tomorrow", move="agent")
        tasks.add("Approve invitation", id="approve", after=["draft"], move="person")
        tasks.add("Design a poster", id="poster", proposed=True)
        afternoon = situations(store)
        now = tasks.now()
        scenes = [
            (
                "What can the agent do?",
                "The draft is planned for tomorrow. The agent can start it today.",
                "daymark ready --move agent",
                listing(tasks.ready(move="agent"), now),
            ),
            (
                "What needs the person?",
                "The deposit has a hard cutoff. Approval will appear when the draft is complete.",
                "daymark ready --move person",
                listing(tasks.ready(move="person"), now),
            ),
            (
                "Where did the poster idea go?",
                "The agenda keeps the suggestion visible until the person decides.",
                "daymark agenda",
                agenda_text(tasks.agenda(), now),
            ),
        ]
        tasks.done("draft", note="Draft is in the event folder.")
        scenes.append(
            (
                "What changes when the draft is done?",
                "Completing the draft releases the approval. The person can review it now.",
                'daymark done draft --note "Draft is in the event folder."\n$ daymark ready --move person',
                listing(tasks.ready(move="person"), now),
            )
        )
    finally:
        store.close()
    out = [
        BEGIN,
        shared_outcome(),
        '<section aria-labelledby="walkthrough"><h2 id="walkthrough">Plan an event</h2>',
        (
            "<p>It is May 1. The venue needs a deposit by May 8. The invitation needs a draft "
            "and an approval. Someone has suggested a poster. Explore the same workspace "
            "from four points of view.</p>"
        ),
    ]
    for i, (question, explanation, command, output) in enumerate(scenes):
        out.extend(
            [
                f'<details name="event-example"{" open" if i == 0 else ""}>',
                f"<summary>{escape(question)}</summary>",
                f"<p>{escape(explanation)}</p>",
                f"<pre><code>$ {escape(command)}\n{escape(output)}</code></pre></details>",
            ]
        )
    return "\n".join([*out, "</section>", afternoon, END])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    original = PAGE.read_text()
    before, section = original.split(BEGIN)
    _, after = section.split(END)
    new = before + walkthrough() + after
    if args.check and original != new:
        raise SystemExit("Walkthrough has drifted. Run uv run python scripts/build_walkthrough.py")
    if not args.check and original != new:
        PAGE.write_text(new)
