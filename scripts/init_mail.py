"""Store the email provider's settings in SSM Parameter Store (ADR-032 decision 7).

    make init-mail FROM='LA Bus Reliability <signin@mail.labusreliability.com>'

Asks for the Resend API key without echoing it, so it never appears on screen, in the shell
history or in a process list, then writes two parameters under /ghost-bus-la/mail/:
`resend-api-key` (SecureString) and `from` (the From header). Running it again replaces both,
which is how a key is rotated. Nothing is printed but the parameter names. The next app deploy
reads them on the VM (deploy/remote-deploy-app.sh) and sign-in turns on.
"""

import getpass
import os
import re
import sys
from typing import Any

import boto3

PREFIX = "/ghost-bus-la/mail/"
KEY_NAME = PREFIX + "resend-api-key"
FROM_NAME = PREFIX + "from"

# The deploy writes both values into a .env file and refuses a key with other characters, and
# a From with a quote, a backslash or a line break. These rules are at least as strict.
_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ADDRESS = r"[^\s<>'\\@]+@[^\s<>'\\@]+\.[^\s<>'\\@]+"
# "Name <local@domain>" or a bare address. A name needs the angle brackets.
_FROM = re.compile(rf"[^<>'\\\n]*\S <{_ADDRESS}>|{_ADDRESS}")


def check(api_key: str, sender: str) -> None:
    if not _KEY.fullmatch(api_key):
        raise ValueError("the key is empty or has unexpected characters")
    if not _FROM.fullmatch(sender):
        raise ValueError("FROM must look like 'Name <address@domain>'")


def store(ssm: Any, api_key: str, sender: str) -> list[str]:
    check(api_key, sender)
    # The sender first: if the second write fails, a sender without a key is harmless, while a
    # key without a sender would stop every app deploy.
    ssm.put_parameter(
        Name=FROM_NAME,
        Value=sender,
        Type="String",
        Overwrite=True,
        Description="From header for outgoing email (scripts/init_mail.py)",
    )
    ssm.put_parameter(
        Name=KEY_NAME,
        Value=api_key,
        Type="SecureString",
        Overwrite=True,
        Description="Resend API key, sending access only (scripts/init_mail.py)",
    )
    return [FROM_NAME, KEY_NAME]


def main(sender: str, ssm: Any = None) -> int:
    if not sender:
        print("usage: make init-mail FROM='Name <address@domain>'")
        return 2
    try:
        check("placeholder", sender)  # fail on a bad FROM before asking for the key
        api_key = getpass.getpass("Resend API key (not shown): ").strip()
        written = store(ssm or boto3.client("ssm", region_name="us-west-2"), api_key, sender)
    except ValueError as error:
        print(f"not stored: {error}")
        return 2
    print("stored: " + ", ".join(written))
    return 0


if __name__ == "__main__":
    # FROM comes from the environment (make exports a command-line variable to its recipes),
    # not from the recipe's text, where a quote or a `$` in a display name would be re-read by
    # the shell.
    sys.exit(main(os.environ.get("FROM", "")))
