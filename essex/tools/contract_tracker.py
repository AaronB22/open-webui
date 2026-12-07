"""
title: Essex Contract Tracker
author: Affirma
description: Live-query the Essex Contract Review Tracker (SharePoint list) via Microsoft Graph (DoD). Resolves person lookups to names.
required_open_webui_version: 0.5.0
requirements: requests
version: 1.2.0
"""

import json
from datetime import date, timedelta
import requests
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        tenant_id: str = Field(default="", description="Entra tenant ID")
        client_id: str = Field(default="", description="App (client) ID")
        client_secret: str = Field(default="", description="App client secret VALUE")
        site_hostname: str = Field(
            default="essexindustries.sharepoint.us", description="SharePoint hostname"
        )
        site_path: str = Field(
            default="/sites/EssexContractReview",
            description="Site server-relative path",
        )
        list_name: str = Field(
            default="Essex Contract Review Tracker",
            description="Display name of the tracker list",
        )
        graph_base: str = Field(
            default="https://dod-graph.microsoft.us/v1.0", description="Graph endpoint"
        )
        login_base: str = Field(
            default="https://login.microsoftonline.us", description="Login endpoint"
        )
        hard_cap: int = Field(default=6000)

    def __init__(self):
        self.valves = self.Valves()
        self._site_id = None
        self._list_id = None
        self._name_map = None
        self._users = None  # lookupId -> display name

    # ---------- auth / basics ----------
    def _token(self):
        r = requests.post(
            f"{self.valves.login_base}/{self.valves.tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": self.valves.client_id,
                "client_secret": self.valves.client_secret,
                "scope": f"{self.valves.graph_base.rsplit('/v1.0',1)[0]}/.default",
                "grant_type": "client_credentials",
            },
            timeout=30,
        )
        r.raise_for_status()
        return r.json()["access_token"]

    def _H(self):
        return {"Authorization": f"Bearer {self._token()}"}

    def _site(self, H):
        """Resolve the site ID dynamically from hostname + path."""
        if self._site_id:
            return self._site_id
        url = (
            f"{self.valves.graph_base}/sites/"
            f"{self.valves.site_hostname}:{self.valves.site_path}"
        )
        r = requests.get(url, headers=H, timeout=30)
        r.raise_for_status()
        self._site_id = r.json()["id"]
        return self._site_id

    def _list(self, H):
        if self._list_id:
            return self._list_id
        site_id = self._site(H)
        r = requests.get(
            f"{self.valves.graph_base}/sites/{site_id}/lists", headers=H, timeout=30
        )
        r.raise_for_status()
        target = self.valves.list_name.lower()
        for l in r.json().get("value", []):
            if target in l["displayName"].lower():
                self._list_id = l["id"]
        return self._list_id

    def _names(self, H, list_id):
        if self._name_map is not None:
            return self._name_map
        m = {}
        r = requests.get(
            f"{self.valves.graph_base}/sites/{self._site(H)}/lists/{list_id}/columns",
            headers=H,
            timeout=30,
        )
        if r.status_code == 200:
            for c in r.json().get("value", []):
                m[c.get("name")] = c.get("displayName", c.get("name"))
        self._name_map = m
        return m

    def _load_users(self, H):
        """Build lookupId -> display name from the site's User Information List."""
        if self._users is not None:
            return self._users
        users = {}
        base = f"{self.valves.graph_base}/sites/{self._site(H)}/lists"
        try:
            url = f"{base}/User Information List/items"
            params = {"expand": "fields", "$top": "500"}
            while url:
                r = requests.get(url, headers=H, params=params, timeout=60)
                if r.status_code != 200:
                    break
                data = r.json()
                for it in data.get("value", []):
                    f = it.get("fields", {})
                    uid = f.get("id") or it.get("id")
                    name = (
                        f.get("Title")
                        or f.get("Name")
                        or f.get("EMail")
                        or f.get("UserName")
                    )
                    if uid and name:
                        users[str(uid)] = name
                url = data.get("@odata.nextLink")
                params = None  # nextLink already carries params
        except Exception:
            pass
        self._users = users
        return users

    def _norm(self, s):
        return str(s or "").strip().lower().replace("-", " ")

    def _all_rows(self, H, list_id, status_filter=""):
        base = (
            f"{self.valves.graph_base}/sites/{self._site(H)}"
            f"/lists/{list_id}/items?expand=fields&$top=200"
        )
        url = base
        headers = dict(H)
        if status_filter:
            url = base + f"&$filter=fields/Status eq '{status_filter}'"
            headers["Prefer"] = "HonorNonIndexedQueriesWarningMayFailRandomly"
        out = []
        r = requests.get(url, headers=headers, timeout=60)
        if status_filter and r.status_code != 200:
            return self._all_rows(H, list_id)
        while True:
            data = r.json()
            out.extend(data.get("value", []))
            nxt = data.get("@odata.nextLink")
            if not nxt or len(out) >= self.valves.hard_cap:
                break
            r = requests.get(nxt, headers=headers, timeout=60)
        # default: newest entries first (by last Modified)
        out.sort(
            key=lambda it: it.get("fields", {}).get("Modified", "") or "", reverse=True
        )
        return out

    def _clean(self, v):
        if isinstance(v, dict):
            if "Url" in v:
                return f"{v.get('Description') or 'Link'}: {v['Url']}"
            return (
                v.get("LookupValue")
                or v.get("Title")
                or v.get("Email")
                or v.get("DisplayName")
                or str(v)
            )
        if isinstance(v, list):
            return ", ".join(str(self._clean(x)) for x in v)
        return v

    def _person_name(self, fields, base, users):
        """Resolve a person field to a name using its LookupId."""
        lid = fields.get(base + "LookupId")
        if lid is not None:
            nm = users.get(str(lid))
            if nm:
                return nm
        return self._clean(fields.get(base))

    # sign-off person fields (base names) -> the actual lookup base
    SIGN = {
        "QA": "QA_x002d_S",
        "ENG": "ENG_x002d_S",
        "OPS": "OPS_x002d_S",
        "PUR": "PUR_x002d_S",
        "SLS": "SLSA2",
    }

    def _fmt(self, item, name_map, users):
        f = item.get("fields", {})
        out = {
            "SO#": f.get("Title", ""),
            "Entry Link": (
                f"https://{self.valves.site_hostname}{self.valves.site_path}/Lists/{self.valves.list_name}/DispForm.aspx?ID="
                + str(item.get("id", ""))
            ).replace(" ", "%20"),
            "Status": f.get("Status", ""),
            "BP Name": f.get("BPName", ""),
            "Contract Type": f.get("ContractType", ""),
            "Product Line": f.get("ProductLine", ""),
            "Facility": f.get("Facility", ""),
            "Receipt Date": f.get("ReceiptDate", ""),
            "Due Date": f.get("DueDate", ""),
            "Launch Date": f.get("DateReported", ""),
            "Comments": f.get("Comments", ""),
        }
        for dept, base in self.SIGN.items():
            done = f.get(dept) in (True, "true", 1)
            signer = self._person_name(f, base, users)
            out[f"{dept}"] = ("approved" if done else "pending") + (
                f" by {signer}" if signer else ""
            )
        for label, base in (
            ("Contract logged by", "Issueloggedby"),
            ("Created By", "Author"),
        ):
            nm = self._person_name(f, base, users)
            if nm:
                out[label] = nm
        for k in list(out.keys()):
            if out[k] in (None, "", []):
                out[k] = "-"
        return out

    def _norm_status(self, status):
        known = {
            "in progress": "In progress",
            "completed": "Completed",
            "new": "New",
            "cancelled": "Cancelled",
        }
        return known.get(self._norm(status), "")

    def _emit(self, matched, name_map, users, max_results, note=""):
        seen = set()
        deduped = []
        for it in matched:
            so = it.get("fields", {}).get("Title")
            if so in seen:
                continue
            seen.add(so)
            deduped.append(it)
        matched = deduped
        results = [self._fmt(it, name_map, users) for it in matched[:max_results]]
        if not results:
            return "No matching contracts were found."
        head = f"{len(results)} contract(s){(' ' + note) if note else ''}:\n"
        return head + json.dumps(results, indent=2, default=str)

    # ===================== tool methods =====================
    def list_headers(self) -> str:
        """List every column (header) in the Contract Review Tracker with its type."""
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        r = requests.get(
            f"{self.valves.graph_base}/sites/{self._site(H)}/lists/{list_id}/columns",
            headers=H,
            timeout=30,
        )
        if r.status_code != 200:
            return f"Error: {r.status_code} {r.text}"
        types = (
            "text", "number", "dateTime", "boolean", "choice", "lookup",
            "personOrGroup", "hyperlinkOrPicture", "currency", "calculated", "note",
        )
        lines = []
        for c in r.json().get("value", []):
            disp = c.get("displayName", c.get("name"))
            ctype = next((t for t in types if t in c), "unknown")
            lines.append(f"{disp} ({ctype})")
        return f"{len(lines)} headers:\n" + "\n".join(lines)

    def _query_by_date(
        self,
        date_field: str = "due",
        after: str = "",
        before: str = "",
        sort: str = "desc",
        status: str = "In progress",
        max_results: int = 50,
    ) -> str:
        fmap = {
            "due": "DueDate",
            "modified": "Modified",
            "receipt": "ReceiptDate",
            "launch": "DateReported",
        }
        fld = fmap.get(date_field.strip().lower(), "DueDate")
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        rows = self._all_rows(H, list_id, self._norm_status(status))
        st = self._norm(status)
        matched = []
        for it in rows:
            f = it.get("fields", {})
            if st and st not in self._norm(f.get("Status")):
                continue
            dv = f.get(fld)
            if not dv:
                continue
            # Compare only YYYY-MM-DD so the boundary dates are inclusive.
            dv_date = str(dv)[:10]
            if after and dv_date < after:
                continue
            if before and dv_date > before:
                continue
            matched.append(it)
        matched.sort(
            key=lambda it: it["fields"].get(fld) or "",
            reverse=(sort.strip().lower() == "desc"),
        )
        return self._emit(
            matched,
            name_map,
            users,
            max_results,
            f"by {date_field} ({'newest' if sort.lower()=='desc' else 'oldest'} first)",
        )

    def get_contract(self, so_number: str) -> str:
        """
        Get the complete details for ONE specific Essex contract by SO number.
        ALWAYS use this tool when the user provides a specific SO number.
        :param so_number: Exact SO number, for example "100018523".
        """
        so_number = str(so_number or "").strip()
        if not so_number:
            return "Provide an SO number."
        return self._query_contracts(so_number=so_number, max_results=1)

    def get_contracts_by_status(
        self, status: str = "In progress", max_results: int = 50
    ) -> str:
        """
        Find contracts with a specific Status.
        :param status: Status: In progress, Completed, New, or Cancelled.
        :param max_results: Maximum number of contracts to return.
        """
        return self._query_contracts(status=status, max_results=max_results)

    def get_contracts_by_bp(self, bp_name: str, max_results: int = 50) -> str:
        """
        Find contracts for a BP, customer, company, or business partner.
        :param bp_name: BP/customer name or partial name.
        :param max_results: Maximum number of contracts to return.
        """
        bp_name = str(bp_name or "").strip()
        if not bp_name:
            return "Provide a BP/customer name."
        return self._query_contracts(bp_name=bp_name, max_results=max_results)

    def get_contracts_by_facility(self, facility: str, max_results: int = 50) -> str:
        """
        Find contracts assigned to a specific Essex facility.
        :param facility: Facility name as it appears in the tracker.
        :param max_results: Maximum number of contracts to return.
        """
        facility = str(facility or "").strip()
        if not facility:
            return "Provide a facility name."
        return self._query_contracts(facility=facility, max_results=max_results)

    def get_pending_department_contracts(
        self, department: str, status: str = "In progress", max_results: int = 50
    ) -> str:
        """
        Find contracts still waiting for approval from one department.
        :param department: QA, ENG, OPS, PUR, or SLS.
        :param status: Optional status restriction. Defaults to In progress.
        :param max_results: Maximum number of contracts to return.
        """
        department = str(department or "").strip().upper()
        aliases = {
            "ENGINEERING": "ENG", "ENG": "ENG",
            "QUALITY": "QA", "QUALITY ASSURANCE": "QA", "QA": "QA",
            "OPERATIONS": "OPS", "OPS": "OPS",
            "PURCHASING": "PUR", "PROCUREMENT": "PUR", "PUR": "PUR",
            "SALES": "SLS", "SLS": "SLS",
        }
        department = aliases.get(department, department)
        return self._query_contracts(
            status=status,
            pending_department=department,
            max_results=max_results,
        )

    def get_contracts_due_between(
        self,
        start_date: str,
        end_date: str,
        status: str = "In progress",
        max_results: int = 50,
    ) -> str:
        """
        Find contracts due within an explicit date range. Dates must be YYYY-MM-DD.
        :param start_date: Inclusive start date in YYYY-MM-DD format.
        :param end_date: Inclusive end date in YYYY-MM-DD format.
        :param status: Contract status. Defaults to In progress. Use "" for all.
        :param max_results: Maximum number of results.
        """
        try:
            date.fromisoformat(start_date)
            date.fromisoformat(end_date)
        except ValueError:
            return "start_date and end_date must use YYYY-MM-DD format."
        if start_date > end_date:
            return "start_date must be on or before end_date."
        return self._query_by_date(
            date_field="due",
            after=start_date,
            before=end_date,
            sort="asc",
            status=status,
            max_results=max_results,
        )

    def get_contracts_due_next_days(
        self, days: int = 30, status: str = "In progress", max_results: int = 50
    ) -> str:
        """
        Find contracts due from today through the next number of days.
        :param days: Number of days into the future. Default 30.
        :param status: Contract status. Defaults to In progress. Use "" for all.
        :param max_results: Maximum number of results.
        """
        try:
            days = int(days)
        except (TypeError, ValueError):
            return "days must be a whole number."
        if days < 0 or days > 3650:
            return "days must be between 0 and 3650."
        start = date.today()
        end = start + timedelta(days=days)
        return self._query_by_date(
            date_field="due",
            after=start.isoformat(),
            before=end.isoformat(),
            sort="asc",
            status=status,
            max_results=max_results,
        )

    def get_overdue_contracts(
        self, status: str = "In progress", max_results: int = 50
    ) -> str:
        """
        Find contracts whose Due Date is before today.
        :param status: Contract status. Defaults to In progress. Use "" for all.
        :param max_results: Maximum number of results.
        """
        yesterday = date.today() - timedelta(days=1)
        return self._query_by_date(
            date_field="due",
            before=yesterday.isoformat(),
            sort="asc",
            status=status,
            max_results=max_results,
        )

    def get_recent_contracts(self, max_results: int = 10) -> str:
        """
        Find the contracts modified most recently, across all statuses.
        :param max_results: Number of recently modified contracts to return.
        """
        return self._query_by_date(
            date_field="modified",
            sort="desc",
            status="",
            max_results=max_results,
        )

    def contracts_signed_off_by(self, user: str, max_results: int = 500) -> str:
        """
        Contracts a person signed off on in ANY department (QA/ENG/OPS/PUR/SLS).
        :param user: name or email of the signer.
        :param max_results: max rows (default 500).
        """
        u = self._norm(user)
        if not u:
            return "Provide a user name."
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        rows = self._all_rows(H, list_id)
        matched = []
        for it in rows:
            f = it.get("fields", {})
            hit = False
            for base in self.SIGN.values():
                nm = self._person_name(f, base, users)
                if nm and u in self._norm(nm):
                    hit = True
                    break
            if hit:
                matched.append(it)
        matched.sort(key=lambda it: it["fields"].get("Modified") or "", reverse=True)

        seen = set()
        out = []
        for it in matched:
            f = it.get("fields", {})
            so = str(f.get("Title") or "").strip()
            if so in seen:
                continue
            seen.add(so)
            link = (
                f"https://{self.valves.site_hostname}{self.valves.site_path}/Lists/{self.valves.list_name}/DispForm.aspx?ID="
                + str(it.get("id", ""))
            ).replace(" ", "%20")
            out.append(
                {
                    "SO#": so or "-",
                    "BP Name": f.get("BPName") or "-",
                    "Status": f.get("Status") or "-",
                    "Date Created": f.get("Created") or "-",
                    "Due Date": f.get("DueDate") or "-",
                    "Entry Link": link,
                }
            )
            if len(out) >= max_results:
                break
        if not out:
            return "No matching contracts were found."
        return f"{len(out)} contract(s) signed off by '{user}':\n" + json.dumps(
            out, indent=2, default=str
        )

    def contracts_created_by(self, user: str, max_results: int = 50) -> str:
        """
        Contracts created/logged by a person (Contract logged by + Created By).
        :param user: name or email of the creator.
        :param max_results: max rows (default 50).
        """
        u = self._norm(user)
        if not u:
            return "Provide a user name."
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        rows = self._all_rows(H, list_id)
        matched = []
        for it in rows:
            f = it.get("fields", {})
            logged = self._person_name(f, "Issueloggedby", users)
            author = self._person_name(f, "Author", users)
            if (logged and u in self._norm(logged)) or (
                author and u in self._norm(author)
            ):
                matched.append(it)
        matched.sort(key=lambda it: it["fields"].get("Created") or "", reverse=True)
        return self._emit(
            matched, name_map, users, max_results, f"created by '{user}' (newest first)"
        )

    def fully_signed_off(self, status: str = "", max_results: int = 100) -> str:
        """
        Find contracts signed off by ALL departments (QA, ENG, OPS, PUR, and SLS).
        :param status: optionally restrict to a Status (e.g. "In progress"). "" for all.
        :param max_results: max rows (default 100).
        """
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        rows = self._all_rows(H, list_id, self._norm_status(status))
        st = self._norm(status)
        depts = ["QA", "ENG", "OPS", "PUR", "SLS"]
        matched = []
        for it in rows:
            f = it.get("fields", {})
            if st and st not in self._norm(f.get("Status")):
                continue
            if all(f.get(d) in (True, "true", 1) for d in depts):
                matched.append(it)
        matched.sort(key=lambda it: it["fields"].get("Modified") or "", reverse=True)
        return self._emit(
            matched, name_map, users, max_results, "signed off by all departments"
        )

    def _query_contracts(
        self,
        status: str = "",
        exclude_status: str = "",
        facility: str = "",
        so_number: str = "",
        bp_name: str = "",
        pending_department: str = "",
        max_results: int = 50,
    ) -> str:
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        rows = self._all_rows(H, list_id, self._norm_status(status))
        st = self._norm(status)
        ex = self._norm(exclude_status)
        fac = self._norm(facility)
        so = self._norm(so_number)
        bp = self._norm(bp_name)
        pdept = pending_department.strip().upper()
        matched = []
        for it in rows:
            f = it.get("fields", {})
            if st and st not in self._norm(f.get("Status")):
                continue
            if ex and ex in self._norm(f.get("Status")):
                continue
            if fac and self._norm(f.get("Facility")) != fac:
                continue
            if so and self._norm(f.get("Title")) != so:
                continue
            if bp and bp not in self._norm(f.get("BPName")):
                continue
            if pdept:
                if pdept not in ("QA", "ENG", "OPS", "PUR", "SLS"):
                    return "pending_department must be QA, ENG, OPS, PUR, or SLS."
                if f.get(pdept) in (True, "true", 1):
                    continue
            matched.append(it)
        return self._emit(matched, name_map, users, max_results)
