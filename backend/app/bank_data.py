from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


AccountNumber = Annotated[str, StringConstraints(pattern=r"^BY[0-9]{2}[A-Z0-9]{24}$")]
TaxNumber = Annotated[str, StringConstraints(pattern=r"^[0-9]{9}$")]
PartyCode = Annotated[str, StringConstraints(pattern=r"^CP-[0-9]{3}$")]
NonEmpty = Annotated[str, StringConstraints(min_length=1)]


class SourceModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Branch(SourceModel):
    id: int
    bic: str | None
    nameBic: str


class ClientType(SourceModel):
    id: int | None
    nameShort: str
    description: str


class Address(SourceModel):
    zip: str
    country: str
    address: str
    region: str


class Contacts(SourceModel):
    chiefPhone: str
    chiefName: str


class Profile(SourceModel):
    id: int
    name: NonEmpty
    branch: Branch
    unp: TaxNumber
    type: ClientType
    lawAddress: Address
    contacts: Contacts
    accounts: list[AccountNumber]


class Counterparty(SourceModel):
    counterparty_id: PartyCode
    name: NonEmpty
    unp: TaxNumber
    account: AccountNumber
    bank: NonEmpty
    bic: NonEmpty


class CounterpartyLink(SourceModel):
    clientId: int
    counterpartyId: PartyCode


def decimal_value(value):
    try:
        return Decimal(value)
    except InvalidOperation as error:
        raise ValueError("Invalid decimal amount") from error


class Balance(SourceModel):
    clientId: int
    accountNumber: AccountNumber
    balance: Annotated[Decimal, Field(max_digits=14, decimal_places=2)]

    @field_validator("balance", mode="before")
    @classmethod
    def exact_amount(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]{1,2})?", value):
            raise ValueError("Balance must be written as a decimal string")
        return decimal_value(value)


class Status(SourceModel):
    id: int
    name: NonEmpty
    businessDescription: str | None
    iconName: str
    statusColor: str


class SourceAttribute(SourceModel):
    enumName: NonEmpty
    value: str


class Document(SourceModel):
    id: int
    attributes: list[SourceAttribute]
    docType: NonEmpty
    status: Status
    customerCreatorId: int
    postClientCreatorId: int
    serviceType: NonEmpty
    isFavorite: bool

    def values(self):
        return {item.enumName: item.value for item in self.attributes}

    @model_validator(mode="after")
    def validate_attributes(self):
        fields = self.values()
        if len(fields) != len(self.attributes):
            raise ValueError("Document has duplicate attributes")
        required = (
            "COMMON_COLUMNS_CUSTOMER_ACCOUNT", "COMMON_COLUMNS_CUSTOMER_UNP",
            "COMMON_COLUMNS_CONTRAGENT", "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER",
            "COMMON_COLUMNS_CONTRAGENT_ACCOUNT", "COMMON_COLUMNS_CONTRAGENT_BANK_BIC",
            "COMMON_COLUMNS_AMOUNT", "COMMON_COLUMNS_DOC_DATE", "PAYMENT_PURPOSE",
        )
        for key in required:
            if not fields.get(key):
                raise ValueError(f"Document is missing {key}")
        amount = decimal_value(fields["COMMON_COLUMNS_AMOUNT"])
        if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
            raise ValueError("Document amount must be positive with at most two decimals")
        datetime.strptime(fields["COMMON_COLUMNS_DOC_DATE"], "%d.%m.%Y")
        if execution := fields.get("COMMON_COLUMNS_DATE_EXECUTION"):
            datetime.strptime(execution, "%d.%m.%Y %H:%M:%S" if len(execution) > 10 else "%d.%m.%Y")
        return self


class DocumentGroup(SourceModel):
    clientId: int
    documents: list[Document]


class BankSource(SourceModel):
    clients: list[Profile]
    counterparties: list[Counterparty]
    links: list[CounterpartyLink]
    balances: list[Balance]
    history: list[DocumentGroup]

    @model_validator(mode="after")
    def validate_relationships(self):
        clients = {item.id for item in self.clients}
        if any(link.clientId not in clients for link in self.links):
            raise ValueError("A directory link refers to an unknown client")
        if any(item.clientId not in clients for item in [*self.balances, *self.history]):
            raise ValueError("A balance or history refers to an unknown client")
        for keys in (
            [item.id for item in self.clients],
            *(item.accounts for item in self.clients),
            [(item.clientId, item.counterpartyId) for item in self.links],
            [(item.clientId, item.accountNumber) for item in self.balances],
            [item.clientId for item in self.history],
            [doc.id for group in self.history for doc in group.documents],
        ):
            if len(keys) != len(set(keys)):
                raise ValueError("Duplicate source identifier or relationship")
        return self

    def integrity_issues(self):
        profiles = {client.id: client for client in self.clients}
        by_client = {client: {} for client in profiles}
        for link in self.links:
            matches = [party for party in self.counterparties if party.counterparty_id == link.counterpartyId]
            if len(matches) == 1:
                by_client[link.clientId][matches[0].unp] = matches[0]
            else:
                yield {"code": "directory.duplicate_code" if matches else "directory.missing_code",
                       "clientId": link.clientId, "counterpartyId": link.counterpartyId}
        duplicate_counts = Counter(item.accountNumber for item in self.balances)
        for balance in self.balances:
            if balance.accountNumber not in profiles[balance.clientId].accounts:
                yield {"code": "balance.account_missing_in_profile", "clientId": balance.clientId}
            if duplicate_counts[balance.accountNumber] > 1:
                yield {"code": "balance.account_shared_by_clients", "clientId": balance.clientId}
        for group in self.history:
            for document in group.documents:
                fields = document.values()
                identity = {"clientId": group.clientId, "documentId": document.id}
                if fields["COMMON_COLUMNS_CUSTOMER_ACCOUNT"] not in profiles[group.clientId].accounts:
                    yield {"code": "history.payer_account_absent", **identity}
                party = by_client[group.clientId].get(fields["COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"])
                if party is None:
                    yield {"code": "history.recipient_absent", **identity}
                elif any(fields[key] != expected for key, expected in (
                    ("COMMON_COLUMNS_CONTRAGENT_ACCOUNT", party.account),
                    ("COMMON_COLUMNS_CONTRAGENT_BANK_BIC", party.bic),
                    ("COMMON_COLUMNS_CONTRAGENT", party.name),
                )):
                    yield {"code": "history.recipient_details_differ", **identity}


SOURCE_PATH = Path(__file__).with_name("fixtures") / "bank_source.json"


def load_source(path=SOURCE_PATH):
    return BankSource.model_validate_json(path.read_bytes())
