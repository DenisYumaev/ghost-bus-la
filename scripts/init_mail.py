"""Store the email provider's settings in SSM Parameter Store (ADR-032 decision 7).

    make init-mail FROM='LA Bus Reliability <signin@mail.labusreliability.com>'

Asks for the Resend API key without echoing it, so it never appears on screen, in the shell
history or in a process list, then writes two parameters under /ghost-bus-la/mail/:
`resend-api-key` (SecureString) and `from` (the From header). Running it again replaces both,
which is how a key is rotated. Nothing is printed but the parameter names. The next app deploy
reads them on the VM (deploy/remote-deploy-app.sh) and sign-in turns on.
"""

import getpass
import re
import sys
from typing import Any

import boto3

PREFIX = "/ghost-bus-la/mail/"
KEY_NAME = PREFIX + "resend-api-key"
FROM_NAME = PREFIX + "from"

# The deploy writes both values into a .env file, so it refuses anything else (same rules).
_KEY = re.compile(r"[A-Za-z0-9_-]+")
# "Name <local@domain>" or a bare address.
_FROM = re.compile(r"(?:[^<>'\n]+ )?<?[^\s<>'@]+@[^\s<>'@]+\.[^\s<>'@]+>?")


def check(api_key: str, sender: str) -> None:
    if not _KEY.fullmatch(api_key):
        raise ValueError("the key is empty or has unexpected characters")
    if not _FROM.fullmatch(sender) or sender.count("<") != sender.count(">"):
        raise ValueError("FROM must look like 'Name <address@domain>'")


def store(ssm: Any, api_key: str, sender: str) -> list[str]:
    check(api_key, sender)
    ssm.put_parameter(
        Name=KEY_NAME,
        Value=api_key,
        Type="SecureString",
        Overwrite=True,
        Description="Resend API key, sending access only (scripts/init_mail.py)",
    )
    ssm.put_parameter(
        Name=FROM_NAME,
        Value=sender,
        Type="String",
        Overwrite=True,
        Description="From header for outgoing email (scripts/init_mail.py)",
    )
    return [KEY_NAME, FROM_NAME]


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[1]:
        print("usage: make init-mail FROM='Name <address@domain>'")
        return 2
    try:
        check("placeholder", argv[1])  # fail on a bad FROM before asking for the key
        api_key = getpass.getpass("Resend API key (not shown): ").strip()
        written = store(boto3.client("ssm", region_name="us-west-2"), api_key, argv[1])
    except ValueError as error:
        print(f"not stored: {error}")
        return 2
    print("stored: " + ", ".join(written))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
