"""The number Suno answers on. Two ways to get one:

- a Suno number: a free one from the operator's Bolna account, for people with an invite;
- your own: connect your Bolna account and pick a number on it. Numbers from a Plivo, Exotel, Twilio or
  Vobiz account connected to Bolna are in the same list.

Either way Suno creates the agent, points the number at it, and the person forwards missed calls to it.
"""

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agent.bolna import Bolna, BolnaError
from agent.build import AGENT_REV, push_agent, push_extractions
from app.accounts import Problem, Vault
from app.caller_vars import caller_vars
from app.config import Settings
from app.contacts import normalize_number
from app.db import OPERATOR_ID, Account, NumberHold, aware, utcnow

log = logging.getLogger("suno.numbers")

# How long a returned pool number stays off limits to everyone but the person who had it.
HOLD = timedelta(days=30)
# A phone rings for up to 45 seconds before it forwards the call.
CHECK_TIME = timedelta(seconds=90)


def forwarding_codes(number: str) -> tuple[str, str]:
    """(on, off). **004* covers unanswered, declined or busy, and unreachable in one go, on Jio, Airtel, Vi
    and BSNL. Indian numbers are dialled with a 0, the way the carriers' own codes are written."""
    digits = re.sub(r"[^\d+]", "", number)
    local = "0" + digits[3:] if digits.startswith("+91") else digits
    return f"**004*{local}#", "##004#"


class Numbers:
    def __init__(self, settings: Settings, vault: Vault, bolna: Callable[[str], Bolna] | None = None):
        self.settings = settings
        self.vault = vault
        self._own_numbers: dict[int, set[str]] = {}  # while a check runs: numbers Bolna may call from
        self._bolna = bolna or (lambda key: Bolna(key, settings.bolna_base_url))

    # ---------- Bolna, as this person ----------

    def bolna(self, account: Account) -> Bolna:
        key = self.vault.unlock(account.bolna_key) if account.bolna_key else self.settings.bolna_api_key
        if not key:
            raise Problem("Suno lost touch with your Bolna account. Connect your key again.", 409)
        return self._bolna(key)

    def _list(self, bolna: Bolna) -> list[dict[str, Any]]:
        data = bolna.list_phone_numbers() or []
        rows = data.get("data", data) if isinstance(data, dict) else data
        return [r for r in rows if isinstance(r, dict) and r.get("phone_number") and r.get("id")]

    def _free_in_pool(self, s: Session, account: Account) -> list[dict[str, Any]]:
        """Numbers on the operator's account that no agent answers and nobody here holds."""
        if not self.settings.bolna_api_key:
            return []
        taken = set(s.scalars(select(Account.number_id).where(Account.number_id.is_not(None))))
        taken |= set(
            s.scalars(
                select(NumberHold.number_id).where(
                    NumberHold.account_id != account.id, NumberHold.released_at > utcnow() - HOLD
                )
            )
        )
        taken_numbers = {
            normalize_number(n) for n in s.scalars(select(Account.number).where(Account.id != account.id)) if n
        }
        mine = {"", account.agent_id if not account.bolna_key else ""}
        return [
            r
            for r in self._list(self._bolna(self.settings.bolna_api_key))
            if str(r["id"]) not in taken
            and normalize_number(str(r["phone_number"])) not in taken_numbers
            and str(r.get("agent_id") or "") in mine
        ]

    # ---------- choosing ----------

    def options(self, s: Session, account: Account) -> dict[str, Any]:
        suno = "invite"
        if account.invited:
            try:
                suno = "ready" if self._free_in_pool(s, account) else "none"
            except BolnaError as err:  # bringing your own must still work
                log.warning("could not read the number pool: %s", err)
                suno = "none"
        connected, own = bool(account.bolna_key), []
        if connected:
            try:
                own = self.own(account)
            except (Problem, BolnaError) as err:
                log.info("account %s has to connect Bolna again: %s", account.id, err)
                connected = False
        return {"suno": suno, "connected": connected, "numbers": own}

    def own(self, account: Account, bolna: Bolna | None = None) -> list[dict[str, Any]]:
        rows = self._list(bolna or self.bolna(account))
        return [
            {
                "id": str(r["id"]),
                "number": str(r["phone_number"]),
                "busy": str(r.get("agent_id") or "") not in ("", account.agent_id),
            }
            for r in rows
        ]

    def connect(self, s: Session, account: Account, key: str) -> list[dict[str, Any]]:
        """Check the key by using it, then keep it. Someone switching keeps their old number until that worked."""
        key = key.strip()
        if not key:
            raise Problem("Paste your Bolna API key.")
        try:
            numbers = self.own(account, self._bolna(key))
        except BolnaError as err:
            if err.status in (401, 403):
                raise Problem("Bolna didn't accept that key. Copy it again, or make a new one.") from None
            raise
        if account.number:
            if not numbers:
                raise Problem("That Bolna account has no phone number yet, so I kept the one you have.")
            self.release(s, account)
        if self.vault.unlock(account.bolna_key) != key:
            self._forget_agent(account)  # it lives on the other Bolna account
            account.bolna_key = self.vault.lock(key)
        s.commit()
        return numbers

    def take_suno(self, s: Session, account: Account) -> None:
        self._need_no_number(account)
        if not account.invited:
            raise Problem("You need an invite for a Suno number. You can use your own instead.", 403)
        for row in self._free_in_pool(s, account):
            if account.bolna_key:
                self._forget_agent(account)
                account.bolna_key = ""
            if self._claim(s, account, row):
                return
        raise Problem("All Suno numbers are taken right now. Check back later, or use your own.", 409)

    def use_own(self, s: Session, account: Account, number_id: str, replace: bool) -> None:
        self._need_no_number(account)
        if not account.bolna_key:
            raise Problem("Connect your Bolna account first.", 409)
        bolna = self.bolna(account)
        row = next((r for r in self._list(bolna) if str(r["id"]) == number_id), None)
        if row is None:
            raise Problem("That number isn't on your Bolna account any more. Check again.", 404)
        if str(row.get("agent_id") or "") not in ("", account.agent_id) and not replace:
            raise Problem("Another agent answers that number. Confirm that Suno should replace it.", 409)
        if not self._claim(s, account, row):
            raise Problem("That number is already used by another Suno account.", 409)

    def _claim(self, s: Session, account: Account, row: dict[str, Any]) -> bool:
        """Hold the number in our database first, so two people can't get the same one, then set it up."""
        account_id = account.id
        account.number, account.number_id = normalize_number(str(row["phone_number"])), str(row["id"])
        account.number_since, account.forwarded_at, account.check_at = utcnow(), None, None
        account.paused = False
        try:
            s.commit()
        except IntegrityError:
            s.rollback()
            s.refresh(s.get(Account, account_id))
            return False
        try:
            self.sync(s, account)
            self.bolna(account).set_inbound_agent(account.agent_id, account.number_id)
        except Exception:
            account.number, account.number_id = "", None
            s.commit()
            raise
        return True

    def release(self, s: Session, account: Account) -> None:
        if account.number:
            number_id = self._stop_answering(account)
            if number_id and not account.bolna_key:
                s.merge(NumberHold(number_id=number_id, account_id=account.id, released_at=utcnow()))
        account.number, account.number_id, account.forwarded_at, account.check_at = "", None, None, None
        account.paused = False
        s.commit()

    def pause(self, s: Session, account: Account, paused: bool) -> None:
        """Paused means Bolna has no agent on the number, so nobody answers it. The number stays theirs."""
        if account.number and paused != account.paused:
            if paused:
                self._stop_answering(account)
            else:
                self.bolna(account).set_inbound_agent(account.agent_id, self._number_id(account))
        account.paused = paused
        s.commit()

    # ---------- checking that missed calls arrive ----------

    def start_check(self, s: Session, account: Account) -> str:
        """Ring the owner's phone. They leave it, so it forwards to Suno, and that call arriving is the proof."""
        bolna = self.bolna(account)
        self._own_numbers[account.id] = {normalize_number(str(r["phone_number"])) for r in self._list(bolna)}
        account.check_at = utcnow()
        s.commit()  # first, because the forwarded call can arrive before make_call returns
        try:
            res = bolna.make_call(account.agent_id, account.phone, user_data=caller_vars(None, check=True))
        except BolnaError:
            account.check_at = None
            s.commit()
            raise
        return str(res.get("execution_id") or res.get("id") or "")

    def is_check(self, account: Account, from_number: str) -> bool:
        """Whether an arriving call is our own check. Anyone else calling meanwhile is a real caller."""
        if account.check_at is None or utcnow() - aware(account.check_at) > CHECK_TIME:
            return False
        ours = {"", account.phone, account.number} | self._own_numbers.get(account.id, set())
        return normalize_number(from_number) in ours

    def _number_id(self, account: Account) -> str:
        if account.number_id:
            return account.number_id
        # A number typed into the single-user version has no id yet.
        rows = self._list(self.bolna(account))
        return next((str(r["id"]) for r in rows if normalize_number(str(r["phone_number"])) == account.number), "")

    def _stop_answering(self, account: Account) -> str:
        number_id = self._number_id(account)
        try:
            if number_id:
                self.bolna(account).unlink_inbound(number_id)
        except BolnaError as err:
            if err.status != 404:  # already gone is fine; anything else would leave Suno answering
                raise
        return number_id

    # ---------- the agent ----------

    def sync(self, s: Session, account: Account, *, keep_voice: bool = True) -> None:
        """Push this person's name, phone and way of answering to their agent, creating it if needed."""
        bolna = self.bolna(account)
        account.agent_id = push_agent(
            bolna,
            account.agent_id,
            keep_voice=keep_voice,
            kind=account.kind,
            name=account.name,
            phone=account.phone,
            base_url=self.settings.base_url,
            hook_token=account.hook_token,
            lookup_token=account.lookup_token,
            telephony_provider=self.settings.telephony_provider,
        )
        account.agent_stale = True
        s.commit()  # keep the id even if the next call fails, so a retry doesn't make a second agent
        push_extractions(bolna, account.agent_id, account.kind)
        account.agent_stale, account.agent_rev = False, AGENT_REV
        s.commit()

    def _forget_agent(self, account: Account) -> None:
        if account.agent_id and account.id != OPERATOR_ID:
            try:
                self.bolna(account).delete_agent(account.agent_id)
            except (Problem, BolnaError) as err:
                log.warning("could not delete agent %s: %s", account.agent_id, err)
        account.agent_id = ""

    def close(self, s: Session, account: Account) -> None:
        """Before deleting an account: stop answering, and remove the agent."""
        try:
            self.release(s, account)
        except Problem as err:  # their key no longer works, so there's nothing we can reach
            log.info("closing account %s without Bolna: %s", account.id, err)
        except BolnaError as err:
            if err.status not in (401, 403):
                raise
        self._forget_agent(account)

    @staticmethod
    def _need_no_number(account: Account) -> None:
        if account.number:
            raise Problem("You already have a number. Change it from Settings.", 409)
