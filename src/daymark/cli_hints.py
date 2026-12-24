"""Point a mistyped command at the one that does the job.

Agents reach for the word other tools use. Each entry is a guess seen in real sessions, with the
command that answers it. Anything else falls back to the closest real name.
"""

import argparse
import difflib
import re

COMMANDS = {
    "search": "daymark find TEXT",
    "next": "daymark ready --brief, or daymark guide",
    "reviews": "daymark swarm GOAL (outstanding reviews for one goal), or daymark inbox",
    "tasks": "daymark ready, or daymark find --kind task",
}
MESSAGE = {
    "list": "daymark inbox --for WHO (this workspace), or daymark message inbox (a messaging server)",
}
FLAGS = {
    ("list", "--project"): "daymark find --project PROJECT, or daymark plan PROJECT for the board",
    ("message", "--for"): "daymark inbox --for WHO; message inbox reads as whoever its token belongs to",
}


def hint(prog, message):
    """A line saying what to run instead, or None when there is nothing useful to say."""
    words = prog.split()[1:]
    if found := re.match(r"argument (\S+): invalid choice: '([^']*)'(?:, maybe you meant [^(]*)? ?\(choose from (.*)\)", message, re.DOTALL):
        argument, guess, choices = found.groups()
        if argument == "COMMAND" and guess in COMMANDS:
            return f"try: {COMMANDS[guess]}"
        if argument == "message_command" and guess in MESSAGE:
            return f"try: {MESSAGE[guess]}"
        close = difflib.get_close_matches(guess, re.findall(r"[\w-]+", choices), n=2)
        return f"did you mean: {', '.join(close)}?" if close else None
    if found := re.match(r"unrecognized arguments: (.*)", message, re.DOTALL):
        for flag in re.findall(r"--[\w-]+", found.group(1)):
            for word in words:
                if (word, flag) in FLAGS:
                    return f"try: {FLAGS[word, flag]}"
    return None


class Parser(argparse.ArgumentParser):
    """An ArgumentParser whose errors say what to run instead of listing every command."""

    # The words typed, so an error raised by the root parser knows which command was meant.
    typed: tuple[str, ...] = ()

    def parse_args(self, args=None, namespace=None):
        Parser.typed = tuple(args or ())
        return super().parse_args(args, namespace)

    def error(self, message):
        command = next((word for word in Parser.typed if word in {"list", "message"}), "")
        advice = hint(f"{self.prog} {command}", message)
        if advice:
            # From Python 3.15 argparse adds its own closest match, which for "search" is "archive".
            message = re.sub(r"(, maybe you meant [^(]*)? ?\(choose from .*\)", "", message, flags=re.DOTALL)
            message = f"{message}\n{advice}"
        super().error(message)
