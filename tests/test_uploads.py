import datetime
from urllib.parse import parse_qs
from urllib.parse import urlsplit

import httpx2
import pytest
import time_machine

from tests.conftest import OWNER
from tests.conftest import TICKET_KEY
from tests.conftest import FakeTribu
from tests.conftest import put_parts
from upload_broker.settings import MIB
from upload_broker.storage import Part
from upload_broker.storage import PartsMismatch
from upload_broker.storage import TooLarge
from upload_broker.storage import UploadNotFound
from upload_broker.ticket import InvalidTicket
from upload_broker.ticket import Owner
from upload_broker.ticket import decode_ticket
from upload_broker.tribu import AlreadyQueued
from upload_broker.tribu import TribuUnavailable
from upload_broker.uploads import EmailDomainNotAllowed
from upload_broker.uploads import OpenedUpload
from upload_broker.uploads import TicketOwnerMismatch
from upload_broker.uploads import Uploads

DATA = b"a" * 5 * MIB + b"b" * 10


def open_upload(
    uploads: Uploads, size: int = len(DATA), owner: Owner = OWNER
) -> OpenedUpload:
    """Open an upload of the given size for the owner."""
    return uploads.open(
        sub="user-1",
        source_id="workspace-1",
        size=size,
        md5="0" * 32,
        title="Workspace",
        owner=owner,
    )


def test_open_hands_out_one_url_per_part(uploads: Uploads) -> None:
    """Opening an upload returns one URL per part, valid for 7 days at most."""
    opened = open_upload(uploads)

    assert opened.part_size == 5 * MIB
    assert [part.number for part in opened.parts] == [1, 2]
    assert opened.expires_at - datetime.datetime.now(
        datetime.UTC
    ) <= datetime.timedelta(days=7)


def test_open_refuses_files_too_large(uploads: Uploads) -> None:
    """Opening an upload refuses files that need too many parts."""
    uploads.storage.max_parts = 1
    with pytest.raises(TooLarge):
        open_upload(uploads, size=6 * 1024 * MIB)


@pytest.mark.parametrize("email", ["ada@academy.test", "Ada@Academy.TEST"])
def test_open_accepts_owners_of_the_allowed_domains(
    uploads: Uploads, email: str
) -> None:
    """Owners of an allowed domain can open an upload, whatever the case."""
    uploads.allowed_email_domains = frozenset({"ministry.test", "academy.test"})
    owner = OWNER.model_copy(update={"email": email})
    assert open_upload(uploads, owner=owner).parts


@pytest.mark.parametrize(
    "email",
    [
        "ada@example.test",
        "ada@sub.academy.test",
        "ada@not-academy.test",
        "ada@academy.test.example.test",
        "ada@academy.test@example.test",
        "academy.test",
        "@academy.test",
        "ada@example.test@academy.test",
        "ada@example.test,ada@academy.test",
        "ada@academy.test\n",
    ],
)
def test_open_refuses_owners_of_other_domains(uploads: Uploads, email: str) -> None:
    """Owners of other domains are refused, and nothing is created in the bucket."""
    uploads.allowed_email_domains = frozenset({"academy.test"})
    owner = OWNER.model_copy(update={"email": email})
    with pytest.raises(EmailDomainNotAllowed):
        open_upload(uploads, owner=owner)

    started = uploads.storage.client.list_multipart_uploads(
        Bucket=uploads.storage.bucket
    )
    assert "Uploads" not in started


def test_uploaded_file_is_completed_and_handed_over_to_tribu(
    uploads: Uploads, tribu_server: FakeTribu
) -> None:
    """Completing assembles the file and sends its details to Tribu."""
    opened = open_upload(uploads)
    parts = put_parts(opened.parts, DATA, opened.part_size)

    ticket = uploads.complete(opened.ticket, "user-1", parts)

    assert ticket.source_id == "workspace-1"
    assert ticket.owner == OWNER
    head = uploads.storage.client.head_object(
        Bucket=uploads.storage.bucket, Key=ticket.key
    )
    assert head["ContentLength"] == len(DATA)
    assert tribu_server.forms == [
        {
            "source-id": "workspace-1",
            "file-url": tribu_server.forms[0]["file-url"],
            "file-size": str(len(DATA)),
            "checksum": "0" * 32,
            "title": "Workspace",
            "owner-mail": OWNER.email,
            "owner-first-name": OWNER.first_name,
            "owner-last-name": OWNER.last_name,
            "secret-key": "tribu-secret-key",
        }
    ]


def test_download_url_expires_with_the_tickets(
    uploads: Uploads, tribu_server: FakeTribu
) -> None:
    """The download URL sent to Tribu lasts as long as the tickets."""
    opened = open_upload(uploads)
    uploads.complete(
        opened.ticket, "user-1", put_parts(opened.parts, DATA, opened.part_size)
    )

    url = tribu_server.forms[0]["file-url"]
    expires = int(parse_qs(urlsplit(url).query)["X-Amz-Expires"][0])
    assert expires == uploads.expiration.total_seconds()


def test_completing_twice_reports_the_archive_already_queued(
    uploads: Uploads,
) -> None:
    """Completing twice reports the archive as already queued."""
    opened = open_upload(uploads)
    parts = put_parts(opened.parts, DATA, opened.part_size)
    uploads.complete(opened.ticket, "user-1", parts)
    with pytest.raises(AlreadyQueued):
        uploads.complete(opened.ticket, "user-1", parts)


def test_completing_again_after_tribu_was_unavailable_hands_over_the_file(
    uploads: Uploads, tribu_server: FakeTribu
) -> None:
    """Completing again after Tribu was unavailable hands the file over."""
    tribu_server.failures = [httpx2.ConnectError("connection refused")]
    opened = open_upload(uploads)
    parts = put_parts(opened.parts, DATA, opened.part_size)
    with pytest.raises(TribuUnavailable):
        uploads.complete(opened.ticket, "user-1", parts)

    uploads.complete(opened.ticket, "user-1", parts)
    assert [form["source-id"] for form in tribu_server.forms] == ["workspace-1"]


def test_missing_parts_lists_only_the_parts_not_received(uploads: Uploads) -> None:
    """Only the parts the bucket has not received get new URLs."""
    opened = open_upload(uploads)
    put_parts(opened.parts[:1], DATA, opened.part_size)

    missing = uploads.missing_parts(opened.ticket, "user-1")

    assert [part.number for part in missing] == [2]


def test_missing_parts_urls_expire_with_the_ticket(uploads: Uploads) -> None:
    """New part URLs expire with the ticket."""
    opened = open_upload(uploads)
    with time_machine.travel(datetime.timedelta(days=6), tick=False):
        missing = uploads.missing_parts(opened.ticket, "user-1")

    expires = int(parse_qs(urlsplit(missing[0].url).query)["X-Amz-Expires"][0])
    assert expires <= datetime.timedelta(days=1).total_seconds()


def test_complete_requires_every_part_in_order(uploads: Uploads) -> None:
    """Completing requires every part, in order."""
    opened = open_upload(uploads)
    parts = put_parts(opened.parts, DATA, opened.part_size)
    with pytest.raises(PartsMismatch):
        uploads.complete(opened.ticket, "user-1", parts[:1])


def test_purged_upload_has_no_missing_parts_to_send(uploads: Uploads) -> None:
    """Asking for the missing parts of a purged upload fails."""
    opened = open_upload(uploads)
    ticket = decode_ticket(opened.ticket, TICKET_KEY)
    uploads.storage.client.abort_multipart_upload(
        Bucket=uploads.storage.bucket, Key=ticket.key, UploadId=ticket.upload_id
    )
    with pytest.raises(UploadNotFound):
        uploads.missing_parts(opened.ticket, "user-1")


@pytest.mark.parametrize("operation", ["missing_parts", "complete"])
def test_ticket_of_another_subject_is_refused(uploads: Uploads, operation: str) -> None:
    """A ticket cannot be used by another subject."""
    opened = open_upload(uploads)
    arguments: list[object] = [opened.ticket, "user-2"]
    if operation == "complete":
        arguments.append([Part(1, '"0"')])
    with pytest.raises(TicketOwnerMismatch):
        getattr(uploads, operation)(*arguments)


def test_forged_ticket_is_refused(uploads: Uploads) -> None:
    """A forged ticket is refused."""
    with pytest.raises(InvalidTicket):
        uploads.missing_parts("forged", "user-1")
