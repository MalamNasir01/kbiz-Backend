from __future__ import annotations

from collections.abc import Iterator

from django.core.files.base import ContentFile
from django.core.files.storage import Storage, storages
from django.core.management.base import BaseCommand, CommandError

FOLDER = "expense_receipts"


def _files(storage: Storage, folder: str) -> Iterator[str]:
    try:
        folders, files = storage.listdir(folder)
    except FileNotFoundError:
        return
    for name in files:
        if name:
            yield f"{folder}/{name}"
    for name in folders:
        yield from _files(storage, f"{folder}/{name.strip('/')}")


def _read(storage: Storage, name: str) -> bytes:
    with storage.open(name, "rb") as f:
        return f.read()


class Command(BaseCommand):
    help = (
        "Move expense receipts left in public storage to private storage. "
        "Only lists them unless --apply is given. Safe to run again."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Move the files.")

    def handle(self, *args, **options):
        public, private = storages["default"], storages["private"]
        names = list(_files(public, FOLDER))
        if not options["apply"]:
            for name in names:
                self.stdout.write(name)
            self.stdout.write(f"{len(names)} receipt(s) in public storage. Use --apply to move them.")
            return

        moved, problems = 0, 0
        for name in names:
            content = _read(public, name)
            if not private.exists(name):
                private.save(name, ContentFile(content))
            # Delete the public copy only once the private one is proven identical
            if private.exists(name) and _read(private, name) == content:
                public.delete(name)
                moved += 1
            else:
                problems += 1
                self.stderr.write(f"Left in place, private copy differs: {name}")
        self.stdout.write(f"Moved {moved} receipt(s) to private storage.")
        if problems:
            raise CommandError(f"{problems} receipt(s) still in public storage.")
