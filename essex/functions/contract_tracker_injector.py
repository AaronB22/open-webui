"""
title: Contract Tracker
author: Affirma
description: Essex Contract Review Tracker as a Filter (answers contract questions from live SharePoint; no hallucination).
required_open_webui_version: 0.5.0
requirements: requests
version: 3.0.0
"""
import json
import re
import requests
from datetime import datetime, timedelta, timezone
from pydantic import BaseModel, Field


class Filter:
    class Valves(BaseModel):
        tenant_id: str = Field(default="", description="Entra tenant ID")
        client_id: str = Field(default="", description="App (client) ID")
        client_secret: str = Field(default="", description="App client secret VALUE")
        site_hostname: str = Field(default="essexindustries.sharepoint.us", description="SharePoint hostname")
        site_path: str = Field(default="/sites/EssexContractReview", description="Site server-relative path")
        list_name: str = Field(default="Essex Contract Review Tracker", description="Tracker list display name")
        graph_base: str = Field(default="https://dod-graph.microsoft.us/v1.0", description="Graph endpoint")
        login_base: str = Field(default="https://login.microsoftonline.us", description="Login endpoint")
        hard_cap: int = Field(default=10000)

    def __init__(self):
        self.valves = self.Valves()
        self._site_id = None
        self._list_id = None
        self._name_map = None
        self._users = None

    def _token(self):
        r = requests.post(
            f"{self.valves.login_base}/{self.valves.tenant_id}/oauth2/v2.0/token",
            data={"client_id": self.valves.client_id,
                  "client_secret": self.valves.client_secret,
                  "scope": f"{self.valves.graph_base.rsplit('/v1.0',1)[0]}/.default",
                  "grant_type": "client_credentials"}, timeout=30)
        r.raise_for_status()
        return r.json()["access_token"]

    def _H(self):
        return {"Authorization": f"Bearer {self._token()}"}

    def _site(self, H):
        """Resolve the site ID dynamically from hostname + path."""
        if self._site_id:
            return self._site_id
        url = (f"{self.valves.graph_base}/sites/"
               f"{self.valves.site_hostname}:{self.valves.site_path}")
        r = requests.get(url, headers=H, timeout=30)
        r.raise_for_status()
        self._site_id = r.json()["id"]
        return self._site_id

    def _list(self, H):
        if self._list_id:
            return self._list_id
        site_id = self._site(H)
        r = requests.get(f"{self.valves.graph_base}/sites/{site_id}/lists",
                         headers=H, timeout=30)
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
            headers=H, timeout=30)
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
        # the hidden user list; pass the name via params so spaces encode correctly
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
                    name = (f.get("Title") or f.get("Name")
                            or f.get("EMail") or f.get("UserName"))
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
        base = (f"{self.valves.graph_base}/sites/{self._site(H)}"
                f"/lists/{list_id}/items?expand=fields&$top=200")
        url = base
        headers = dict(H)
        # Always send the Prefer header; some large-list queries need it even
        # without a status filter, and it is harmless otherwise.
        headers["Prefer"] = "HonorNonIndexedQueriesWarningMayFailRandomly"
        if status_filter:
            url = base + f"&$filter=fields/Status eq '{status_filter}'"
        out = []
        while url:
            r = requests.get(url, headers=headers, timeout=60)
            if r.status_code != 200:
                # if a status-filtered query fails, retry unfiltered once
                if status_filter:
                    return self._all_rows(H, list_id)
                break
            data = r.json()
            out.extend(data.get("value", []))
            url = data.get("@odata.nextLink")
            if len(out) >= self.valves.hard_cap:
                break
        out.sort(key=lambda it: it.get("fields", {}).get("Modified", "") or "", reverse=True)
        return out

    def _clean(self, v):
        if isinstance(v, dict):
            if "Url" in v:
                return f"{v.get('Description') or 'Link'}: {v['Url']}"
            return (v.get("LookupValue") or v.get("Title") or v.get("Email")
                    or v.get("DisplayName") or str(v))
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
        # fall back to any direct value
        return self._clean(fields.get(base))

    # sign-off person fields (base names) -> the actual lookup base
    SIGN = {"QA": "QA_x002d_S", "ENG": "ENG_x002d_S", "OPS": "OPS_x002d_S",
            "PUR": "PUR_x002d_S", "SLS": "SLSA2"}

    def _fmt(self, item, name_map, users):
        f = item.get("fields", {})
        out = {
            "SO#": f.get("Title", ""),
            "Entry Link": (f"https://{self.valves.site_hostname}{self.valves.site_path}/Lists/{self.valves.list_name}/DispForm.aspx?ID=" + str(item.get("id",""))).replace(" ", "%20"),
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
        # approvals with resolved signer names
        for dept, base in self.SIGN.items():
            done = f.get(dept) in (True, "true", 1)
            signer = self._person_name(f, base, users)
            out[f"{dept}"] = ("approved" if done else "pending") + (f" by {signer}" if signer else "")
        # who created / logged it
        for label, base in (("Contract logged by", "Issueloggedby"),
                            ("Created By", "Author")):
            nm = self._person_name(f, base, users)
            if nm:
                out[label] = nm
        # show empty core fields as "-" so every entry has consistent data
        for k in list(out.keys()):
            if out[k] in (None, "", []):
                out[k] = "-"
        return out

    def _norm_status(self, status):
        known = {"in progress": "In progress", "completed": "Completed",
                 "new": "New", "cancelled": "Cancelled"}
        return known.get(self._norm(status), "")

    def _emit(self, matched, name_map, users, max_results, note=""):
        # de-duplicate by SO# (Title), preserving order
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

    # ===================== query methods =====================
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
            headers=H, timeout=30)
        if r.status_code != 200:
            return f"Error: {r.status_code} {r.text}"
        types = ("text","number","dateTime","boolean","choice","lookup",
                 "personOrGroup","hyperlinkOrPicture","currency","calculated","note")
        lines = []
        for c in r.json().get("value", []):
            disp = c.get("displayName", c.get("name"))
            ctype = next((t for t in types if t in c), "unknown")
            lines.append(f"{disp} ({ctype})")
        return f"{len(lines)} headers:\n" + "\n".join(lines)

    def diagnostic(self) -> str:
        """Diagnostic: report site id, list id, and row scan count as seen inside this environment."""
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        try:
            site = self._site(H)
        except Exception as e:
            return f"_site failed: {e}"
        list_id = self._list(H)
        if not list_id:
            return f"site={site}\nlist not found"
        try:
            rows = self._all_rows(H, list_id)
            n = len(rows)
            boeing = sum(1 for it in rows if "boeing" in str(it.get("fields",{}).get("BPName","")).lower())
            return f"site={site}\nlist_id={list_id}\nrows_scanned={n}\nboeing_in_scan={boeing}"
        except Exception as e:
            return f"site={site}\nlist_id={list_id}\n_all_rows failed: {e}"

    def query_by_date(self, date_field: str = "due", after: str = "", before: str = "",
                      sort: str = "desc", status: str = "In progress",
                      max_results: int = 50) -> str:
        """
        Contracts filtered/sorted by a date field.
        :param date_field: "due", "modified", "receipt", or "launch".
        :param after: only on/after this ISO date (e.g. "2026-01-01"). Optional.
        :param before: only on/before this ISO date. Optional.
        :param sort: "desc" (newest/latest first, default) or "asc" (oldest/soonest first).
        :param status: restrict to a Status (default "In progress"; "" for all).
        :param max_results: max rows (default 50).
        """
        fmap = {"due":"DueDate","modified":"Modified","receipt":"ReceiptDate","launch":"DateReported"}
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
            if after and dv < after:
                continue
            if before and dv > before:
                continue
            matched.append(it)
        matched.sort(key=lambda it: it["fields"].get(fld) or "", reverse=(sort.strip().lower()=="desc"))
        return self._emit(matched, name_map, users, max_results,
                          f"by {date_field} ({'newest' if sort.lower()=='desc' else 'oldest'} first)")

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
        # newest first
        matched.sort(key=lambda it: it["fields"].get("Modified") or "", reverse=True)

        seen = set()
        out = []
        for it in matched:
            f = it.get("fields", {})
            so = str(f.get("Title") or "").strip()
            if so in seen:
                continue
            seen.add(so)
            link = (f"https://{self.valves.site_hostname}{self.valves.site_path}/Lists/{self.valves.list_name}/DispForm.aspx?ID=" + str(it.get("id", ""))).replace(" ", "%20")
            out.append({
                "SO#": so or "-",
                "BP Name": f.get("BPName") or "-",
                "Status": f.get("Status") or "-",
                "Date Created": f.get("Created") or "-",
                "Due Date": f.get("DueDate") or "-",
                "Entry Link": link,
            })
            if len(out) >= max_results:
                break
        if not out:
            return "No matching contracts were found."
        return f"{len(out)} contract(s) signed off by '{user}':\n" + json.dumps(out, indent=2, default=str)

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
            if (logged and u in self._norm(logged)) or (author and u in self._norm(author)):
                matched.append(it)
        # newest created first
        matched.sort(key=lambda it: it["fields"].get("Created") or "", reverse=True)
        return self._emit(matched, name_map, users, max_results, f"created by '{user}' (newest first)")

    def fully_signed_off(self, status: str = "", max_results: int = 100) -> str:
        """
        Find contracts that have been signed off by ALL departments
        (QA, ENG, OPS, PUR, and SLS all approved).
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
        return self._emit(matched, name_map, users, max_results, "signed off by all departments")

    def contracts_for_customer(self, customer: str, status: str = "",
                               max_results: int = 100) -> str:
        """
        Contracts with a given customer / business partner (BP Name).
        Matches loosely (case-insensitive, partial).
        :param customer: customer / BP name, e.g. "Boeing".
        :param status: optional Status filter ("" = all statuses).
        :param max_results: max rows (default 100).
        """
        c = self._norm(customer)
        if not c:
            return "Provide a customer name."
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)

        # Server-side filter on BPName (startswith) so we don't scan all rows.
        cust = customer.strip().replace("'", "''")
        matched = []
        try:
            url = (f"{self.valves.graph_base}/sites/{self._site(H)}"
                   f"/lists/{list_id}/items?expand=fields"
                   f"&$filter=startswith(fields/BPName,'{cust}')&$top=200")
            hdr = dict(H)
            hdr["Prefer"] = "HonorNonIndexedQueriesWarningMayFailRandomly"
            while url:
                r = requests.get(url, headers=hdr, timeout=60)
                if r.status_code != 200:
                    matched = None  # signal fallback
                    break
                data = r.json()
                matched.extend(data.get("value", []))
                url = data.get("@odata.nextLink")
        except Exception:
            matched = None

        # Fallback to full scan if the server-side filter failed
        if matched is None:
            rows = self._all_rows(H, list_id, self._norm_status(status))
            c = self._norm(customer)
            matched = []
            for it in rows:
                f = it.get("fields", {})
                bp = self._norm(f.get("BPName")) or self._norm(f.get("BPNameSingle"))
                if c in bp:
                    matched.append(it)

        # apply optional status filter in-memory (covers both paths)
        st = self._norm(status)
        if st:
            matched = [it for it in matched if st in self._norm(it.get("fields", {}).get("Status"))]

        matched.sort(key=lambda it: it["fields"].get("Modified") or "", reverse=True)
        return self._emit(matched, name_map, users, max_results, f"with customer '{customer}'")

    def contracts_due_soon_or_overdue(self, days: int = 30, status: str = "",
                                      max_results: int = 100) -> str:
        """
        Contracts due within the next N days, PLUS anything already overdue
        (due date in the past). Sorted soonest/most-overdue first.
        :param days: look-ahead window in days (default 30).
        :param status: optional Status filter ("" = all statuses).
        :param max_results: max rows (default 100).
        """
        from datetime import datetime, timedelta, timezone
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
        cutoff = (datetime.now(timezone.utc) + timedelta(days=int(days))).isoformat()
        matched = []
        for it in rows:
            f = it.get("fields", {})
            if st and st not in self._norm(f.get("Status")):
                continue
            dv = f.get("DueDate")
            if not dv:
                continue
            # include everything due on/before the cutoff (covers overdue + next N days)
            if dv <= cutoff:
                matched.append(it)
        matched.sort(key=lambda it: it["fields"].get("DueDate") or "")  # soonest/overdue first
        return self._emit(matched, name_map, users, max_results,
                          f"due within {days} days or overdue (soonest first)")

    def contracts_due_between(self, start: str, end: str, status: str = "",
                              max_results: int = 100) -> str:
        """
        Contracts with a Due Date between two dates (inclusive).
        Uses a server-side date filter so it does not scan the whole list.
        """
        if not (start.strip() and end.strip()):
            return "Provide both start and end dates (YYYY-MM-DD)."
        try:
            H = self._H()
        except Exception as e:
            return f"Auth error: {e}"
        list_id = self._list(H)
        if not list_id:
            return "Tracker list not found."
        name_map = self._names(H, list_id)
        users = self._load_users(H)
        s = start.strip()
        e = end.strip()
        flt = (f"fields/DueDate ge '{s}T00:00:00Z' and "
               f"fields/DueDate le '{e}T23:59:59Z'")
        url = (f"{self.valves.graph_base}/sites/{self._site(H)}"
               f"/lists/{list_id}/items?expand=fields&$top=200&$filter={flt}")
        hdr = dict(H)
        hdr["Prefer"] = "HonorNonIndexedQueriesWarningMayFailRandomly"
        matched = []
        try:
            while url:
                r = requests.get(url, headers=hdr, timeout=60)
                if r.status_code != 200:
                    matched = None
                    break
                data = r.json()
                matched.extend(data.get("value", []))
                url = data.get("@odata.nextLink")
                if len(matched) >= self.valves.hard_cap:
                    break
        except Exception:
            matched = None
        if matched is None:
            rows = self._all_rows(H, list_id)
            matched = []
            for it in rows:
                dv = it.get("fields", {}).get("DueDate")
                if dv and s <= dv[:len(s)] and dv[:len(e)] <= e:
                    matched.append(it)
        if status.strip():
            stn = self._norm(status)
            matched = [it for it in matched
                       if stn in self._norm(it.get("fields", {}).get("Status"))]
        matched.sort(key=lambda it: it["fields"].get("DueDate") or "")
        return self._emit(matched, name_map, users, max_results,
                          f"due between {s} and {e} (soonest first)")

    def contracts_person_needs_to_sign(self, user: str, dept: str,
                                       max_results: int = 200) -> str:
        """
        Contracts that a person still needs to sign off on, for their department.
        Lists contracts where the given department is NOT yet signed. The person
        is used to scope the request to their role; the dept determines the field.
        :param user: person's name (for context / reporting).
        :param dept: their department: QA, ENG, OPS, PUR, or SLS.
        :param max_results: max rows (default 200).
        """
        d = dept.strip().upper()
        if d not in ("QA", "ENG", "OPS", "PUR", "SLS"):
            return "dept must be one of QA, ENG, OPS, PUR, SLS."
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
            # dept boolean True = already signed; we want NOT signed
            if f.get(d) in (True, "true", 1):
                continue
            # only meaningful for active contracts (skip completed/cancelled)
            stx = self._norm(f.get("Status"))
            if "completed" in stx or "cancelled" in stx:
                continue
            matched.append(it)
        matched.sort(key=lambda it: it["fields"].get("DueDate") or "")
        return self._emit(matched, name_map, users, max_results,
                          f"pending {d} sign-off (for {user})")

    def query_contracts(self, status: str = "", exclude_status: str = "",
                        facility: str = "", so_number: str = "",
                        pending_department: str = "", max_results: int = 50) -> str:
        """
        General search. Filters combine (AND).
        Valid Status: "In progress", "Completed", "New", "Cancelled".
        :param status: only this exact Status.
        :param exclude_status: exclude Status containing this text.
        :param facility: filter by Facility.
        :param so_number: exact SO# (Title).
        :param pending_department: only contracts where this dept is NOT approved (QA/ENG/OPS/PUR/SLS).
        :param max_results: max rows (default 50).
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

        # Fast path: exact SO# lookup -> query SharePoint directly by Title,
        # so it never depends on the row-scan cap.
        if so_number.strip():
            so_val = so_number.strip().replace("'", "''")
            url = (f"{self.valves.graph_base}/sites/{self._site(H)}"
                   f"/lists/{list_id}/items?expand=fields"
                   f"&$filter=fields/Title eq '{so_val}'")
            hdr = dict(H)
            hdr["Prefer"] = "HonorNonIndexedQueriesWarningMayFailRandomly"
            r = requests.get(url, headers=hdr, timeout=60)
            if r.status_code == 200:
                direct = r.json().get("value", [])
                if direct:
                    return self._emit(direct, name_map, users, max_results)
            # fall through to full scan if direct lookup finds nothing

        rows = self._all_rows(H, list_id, self._norm_status(status))
        st = self._norm(status); ex = self._norm(exclude_status)
        fac = self._norm(facility); so = self._norm(so_number)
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
            if pdept:
                if pdept not in ("QA","ENG","OPS","PUR","SLS"):
                    return "pending_department must be QA, ENG, OPS, PUR, or SLS."
                if f.get(pdept) in (True,"true",1):
                    continue
            matched.append(it)
        return self._emit(matched, name_map, users, max_results)

    # ==================== ROUTER ====================
    def _route(self, text: str) -> str:
        if not text.strip():
            return "Ask me about the contract tracker (a contract SO#, a customer, due dates, or sign-offs)."
        low = text.lower()

        # 0) date-range questions FIRST (so dates aren't mistaken for SO numbers)
        if "between" in low:
            s, e = self._find_dates(text)
            if s and e:
                return self.contracts_due_between(start=s, end=e)
            return "Give me two dates, e.g. 'between 2026-01-01 and 2026-08-08'."

        if "overdue" in low or ("due" in low and ("next" in low or "soon" in low or "day" in low)):
            return self.contracts_due_soon_or_overdue(days=self._find_days(text))

        # 1) specific SO# lookup
        so = self._find_so(text)
        if so and ("so" in low or "contract" in low or "status" in low or "due" in low or "sign" in low):
            return self.query_contracts(so_number=so)

        # 2) signed off by a person
        if "signed off" in low or "sign off" in low or "signed by" in low:
            if "need" in low or "still" in low or "pending" in low or "waiting" in low:
                dept = self._find_dept(text)
                name = self._extract_name(text)
                if dept:
                    return self.contracts_person_needs_to_sign(user=name or "", dept=dept)
                return "Tell me which department (QA, ENG, OPS, PUR, SLS) plus the person."
            name = self._extract_name(text)
            if name:
                return self.contracts_signed_off_by(user=name)
            return "Tell me whose sign-offs to look up."

        # 3) fully signed off
        if ("all departments" in low or "all depts" in low or "fully" in low
                or "every department" in low):
            return self.fully_signed_off()

        # 6) created by
        if "created by" in low or "logged by" in low:
            name = self._extract_name(text)
            if name:
                return self.contracts_created_by(user=name)

        # 7) customer / BP
        if "with" in low or "customer" in low or "for" in low:
            cust = self._extract_customer(text)
            if cust:
                return self.contracts_for_customer(customer=cust)

        # 8) headers
        if "header" in low or "field" in low or "column" in low:
            return self.list_headers()

        return ("I can look up: a contract by SO#, contracts with a customer, "
                "contracts due in the next N days or overdue, contracts due between two dates, "
                "what a person has signed off on, or what a department still needs to sign. "
                "Try naming a customer, an SO#, dates, or a person.")

    def _last_user_message(self, body):
        msgs = body.get("messages", [])
        for m in reversed(msgs):
            if m.get("role") == "user":
                c = m.get("content", "")
                if isinstance(c, list):
                    # multimodal: pull text parts
                    c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
                return c or ""
        return ""

    def _find_dept(self, text):
        t = text.upper()
        for d in ("QA", "ENG", "OPS", "PUR", "SLS"):
            if re.search(r"\b" + d + r"\b", t):
                return d
        return ""

    def _find_dates(self, text):
        # matches YYYY-MM-DD or MM-DD-YYYY or MM/DD/YYYY
        iso = re.findall(r"\d{4}-\d{2}-\d{2}", text)
        if len(iso) >= 2:
            return iso[0], iso[1]
        mdy = re.findall(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
        def to_iso(m):
            mm, dd, yy = m
            return f"{yy}-{int(mm):02d}-{int(dd):02d}"
        if len(mdy) >= 2:
            return to_iso(mdy[0]), to_iso(mdy[1])
        if len(iso) == 1:
            return iso[0], iso[0]
        return "", ""

    def _find_days(self, text):
        m = re.search(r"(\d+)\s*day", text.lower())
        return int(m.group(1)) if m else 30

    def _find_so(self, text):
        # strip ISO dates first so date digits aren't read as SO numbers
        cleaned = re.sub(r"\d{4}-\d{2}-\d{2}", " ", text)
        m = re.search(r"\b(SU?\d{4,}|\d{6,})\b", cleaned, re.IGNORECASE)
        return m.group(1) if m else ""

    def _extract_name(self, text):
        # grab capitalized name after 'by' or before 'signed/needs'
        m = re.search(r"by\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})", text)
        if m:
            return m.group(1).strip()
        m = re.search(r"(?:has|what|does)\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})", text)
        if m:
            return m.group(1).strip()
        # fallback: any two capitalized words
        m = re.search(r"([A-Z][a-zA-Z.'-]+\s+[A-Z][a-zA-Z.'-]+)", text)
        return m.group(1).strip() if m else ""

    def _extract_customer(self, text):
        m = re.search(r"(?:with|for|customer)\s+([A-Za-z][\w&.\- ]{2,40})", text, re.IGNORECASE)
        if m:
            cust = m.group(1).strip()
            cust = re.split(r"\b(due|status|contract|that|which|and|signed)\b", cust, 1)[0].strip()
            return cust
        return ""

    # ==================== FILTER ENTRY ====================
    async def inlet(self, body: dict, __user__: dict = None) -> dict:
        try:
            text = self._last_user_message(body)
            if not text.strip():
                return body
            answer = self._route(text)
            # Inject the real answer as system context so the model relays it verbatim.
            sys_msg = {
                "role": "system",
                "content": (
                    "You are the Contract Tracker. The following is the AUTHORITATIVE result "
                    "from the live contract database for the user's question. Relay it to the user "
                    "exactly as data; do NOT invent, add, or change any SO number, date, name, or link. "
                    "If it says no matches, say exactly that.\n\n=== RESULT ===\n" + answer
                ),
            }
            msgs = body.get("messages", [])
            msgs.insert(0, sys_msg)
            body["messages"] = msgs
        except Exception as e:
            msgs = body.get("messages", [])
            msgs.insert(0, {"role": "system", "content": f"Contract Tracker error: {e}"})
            body["messages"] = msgs
        return body
