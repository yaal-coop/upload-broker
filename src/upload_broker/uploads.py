import dataclasses
import datetime
import re

from upload_broker.storage import Part
from upload_broker.storage import PartsMismatch
from upload_broker.storage import PresignedPart
from upload_broker.storage import Storage
from upload_broker.ticket import InvalidTicket
from upload_broker.ticket import Owner
from upload_broker.ticket import Ticket
from upload_broker.ticket import decode_ticket
from upload_broker.ticket import encode_ticket
from upload_broker.tribu import Tribu

EMAIL = re.compile(r"[^@\s,;<>]+@([^@\s,;<>]+)")


class TicketOwnerMismatch(InvalidTicket):
    """The ticket was issued to another subject."""


class EmailDomainNotAllowed(Exception):
    """The email domain of the owner is not in the allowed domains."""


@dataclasses.dataclass(frozen=True)
class OpenedUpload:
    ticket: str
    part_size: int
    expires_at: datetime.datetime
    parts: list[PresignedPart]


class Uploads:
    """Upload operations, authorized by signed tickets."""

    def __init__(
        self,
        storage: Storage,
        tribu: Tribu,
        ticket_key: str,
        expiration: datetime.timedelta,
        allowed_email_domains: frozenset[str] = frozenset(),
    ) -> None:
        self.storage = storage
        self.tribu = tribu
        self.ticket_key = ticket_key
        self.expiration = expiration
        self.allowed_email_domains = allowed_email_domains

    def open(
        self,
        sub: str,
        source_id: str,
        size: int,
        md5: str,
        title: str,
        owner: Owner,
    ) -> OpenedUpload:
        """Start an upload and return the URLs of all its parts."""
        self._check_email_domain(owner.email)
        part_size = self.storage.part_size(size)
        key, upload_id = self.storage.start(source_id)
        expires_at = (
            datetime.datetime.now(datetime.UTC).replace(microsecond=0) + self.expiration
        )
        ticket = Ticket(
            sub=sub,
            exp=int(expires_at.timestamp()),
            key=key,
            upload_id=upload_id,
            size=size,
            md5=md5,
            part_size=part_size,
            source_id=source_id,
            title=title,
            owner=owner,
        )
        parts = self.storage.presign_parts(
            key, upload_id, list(range(1, ticket.part_count + 1)), self.expiration
        )
        return OpenedUpload(
            ticket=encode_ticket(ticket, self.ticket_key),
            part_size=part_size,
            expires_at=expires_at,
            parts=parts,
        )

    def missing_parts(self, ticket_value: str, sub: str) -> list[PresignedPart]:
        """Return new URLs for the parts the bucket has not received yet.

        The URLs expire with the ticket.
        """
        ticket = self._ticket(ticket_value, sub)
        received = {
            part.number
            for part in self.storage.received_parts(ticket.key, ticket.upload_id)
        }
        missing = [
            number
            for number in range(1, ticket.part_count + 1)
            if number not in received
        ]
        remaining = datetime.datetime.fromtimestamp(
            ticket.exp, datetime.UTC
        ) - datetime.datetime.now(datetime.UTC)
        return self.storage.presign_parts(
            ticket.key, ticket.upload_id, missing, remaining
        )

    def complete(self, ticket_value: str, sub: str, parts: list[Part]) -> Ticket:
        """Assemble the object, hand it over to Tribu, and return the ticket.

        Completing an upload twice sends it to Tribu twice.
        """
        ticket = self._ticket(ticket_value, sub)
        if [part.number for part in parts] != list(range(1, ticket.part_count + 1)):
            raise PartsMismatch
        self.storage.complete(ticket.key, ticket.upload_id, parts, ticket.size)
        self.tribu.add(
            ticket, self.storage.presign_download(ticket.key, self.expiration)
        )
        return ticket

    def _check_email_domain(self, email: str) -> None:
        if not self.allowed_email_domains:
            return
        match = EMAIL.fullmatch(email)
        if not match or match[1].lower() not in self.allowed_email_domains:
            raise EmailDomainNotAllowed

    def _ticket(self, value: str, sub: str) -> Ticket:
        ticket = decode_ticket(value, self.ticket_key)
        if ticket.sub != sub:
            raise TicketOwnerMismatch
        return ticket
