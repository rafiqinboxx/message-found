from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from html import escape
import io
import json
from pathlib import Path
import re
from math import ceil
from typing import Any, Mapping
from urllib.parse import urlparse, urlencode
from xml.sax.saxutils import escape as xml_escape, quoteattr
import zipfile

from . import active_support
from .domain import STAGES, LAST_STAGE


APP_ROOT = Path(__file__).resolve().parents[3]
STATIC_ROOT = Path(__file__).with_name("static").resolve()
TEMPLATE_ROOT = Path(__file__).with_name("templates").resolve()
APPROVED = json.loads(
    (APP_ROOT / "config" / "message_found_approved_demo.json").read_text(encoding="utf-8")
)
PROGRESS_NOW = {
    1: "Reading your topic and planning where to look",
    2: "Finding conversations that match your market",
    3: "Reading audience conversations in detail",
    4: "Spotting experiences that repeat",
    5: "Confirming what repeats across independent sources",
}


def _logo(size: int = 28) -> str:
    return f'''<svg width="{size}" height="{size}" viewBox="0 0 48 48" fill="none" aria-hidden="true"><rect x="12" y="8.4" width="29" height="3.2" rx="1.6" fill="#B6C4CB"/><rect x="7" y="14.7" width="22" height="4.6" rx="2.3" fill="#1F5F5B"/><rect x="15" y="22.4" width="17" height="3.2" rx="1.6" fill="#B6C4CB"/><rect x="7" y="28.7" width="22" height="4.6" rx="2.3" fill="#1F5F5B"/><rect x="10" y="36.4" width="25" height="3.2" rx="1.6" fill="#B6C4CB"/></svg>'''


def _workspace_script() -> str:
    return (STATIC_ROOT / "message-found" / "workspace.js").read_text(encoding="utf-8")


def _layout(
    title: str, content: str, *, nav: bool = True, csrf: str = "",
    preview: Mapping[str, Any] | None = None, active: str = "", center: bool = False,
) -> str:
    del preview
    if not nav:
        chrome = f'<main class="main" id="main">{content}</main>'
    else:
        new_current = ' aria-current="page"' if active == "new" else ""
        library_current = ' aria-current="page"' if active == "library" else ""
        account_current = ' aria-current="page"' if active == "account" else ""
        rail = f'''<aside class="rail"><a class="brand" href="/research/new">{_logo()}<span class="brand-name">Message Found</span></a><div class="rail-label">Research</div><nav class="rail-nav" aria-label="Research"><a class="rail-link" href="/research/new"{new_current}>New Research</a><a class="rail-link" href="/research"{library_current}>Your Research</a></nav><div style="flex:1"></div><div class="rail-foot"><a class="rail-link" href="/account"{account_current}>Account / Settings</a><form method="post" action="/logout"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="rail-link" type="submit">Sign Out</button></form></div></aside>'''
        top = f'''<div style="flex:1;min-width:0"><div class="topbar"><div style="display:flex;align-items:center;gap:10px">{_logo(24)}<span class="brand-name" style="font-size:15px">Message Found</span></div><button class="icon-btn" type="button" data-open-drawer aria-label="Open navigation" aria-expanded="false"><span class="burger" aria-hidden="true"><span></span><span></span><span></span></span></button></div><main class="main{' center' if center else ''}" id="main">{content}</main></div>'''
        drawer = f'''<div class="scrim" data-drawer-scrim hidden></div><aside class="drawer" data-drawer hidden aria-label="Mobile navigation"><div class="drawer-head"><div style="display:flex;align-items:center;gap:10px">{_logo(24)}<span class="brand-name" style="font-size:15px">Message Found</span></div><button class="icon-btn" type="button" data-close-drawer aria-label="Close navigation">✕</button></div><div class="rail-label">Research</div><nav class="rail-nav" aria-label="Research"><a class="rail-link" href="/research/new"{new_current}>New Research</a><a class="rail-link" href="/research"{library_current}>Your Research</a></nav><div style="flex:1"></div><div class="rail-foot"><a class="rail-link" href="/account"{account_current}>Account / Settings</a><form method="post" action="/logout"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="rail-link" type="submit">Sign Out</button></form></div></aside>'''
        chrome = f'<div class="app">{rail}{top}</div>{drawer}'
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)} — Message Found</title><link rel="icon" href="/static/message-found/message-found-favicon-32.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/fonts/instrument-sans.css"><link rel="stylesheet" href="/static/message-found/workspace.css?v=approved-v22-progress-target-reached"></head><body>{chrome}<div id="live" class="sr" role="status" aria-live="polite"></div><script>{_workspace_script()}</script></body></html>'''


#: The one public home of the site. Canonical, sitemap and social-preview URLs always name it, whichever host served
#: the page, so search engines index the homepage once.
PUBLIC_ORIGIN = "https://messagefound.com"
PUBLIC_HOSTS = frozenset({"messagefound.com", "www.messagefound.com"})
#: The application host: where founders sign in, and where the session cookie lives.
APP_ORIGIN = "https://app.messagefound.com"

#: An off-screen field no person sees or reaches with the keyboard. Automated form fillers complete it; the server
#: then accepts the request without storing it. Nothing visible changes.
HONEYPOT_FIELD = "website"
_HONEYPOT = (
    '<div aria-hidden="true" style="position:absolute;left:-10000px;top:auto;width:1px;height:1px;overflow:hidden">'
    f'<label for="mf-website">Website</label><input id="mf-website" type="text" name="{HONEYPOT_FIELD}" '
    'tabindex="-1" autocomplete="off" value=""></div>'
)


def _public_page(signed_in: bool, host: str = "") -> str:
    """The approved homepage, unchanged apart from its metadata, the sign-in link's host and an invisible honeypot.

    `host` is the hostname that served the request. On the public domain Sign In points at the application host;
    anywhere else (the application host itself, or a local server) the homepage is a duplicate and is marked noindex.
    """
    page = (TEMPLATE_ROOT / "message-found-homepage.html").read_text(encoding="utf-8")
    page = page.replace("{{ORIGIN}}", PUBLIC_ORIGIN)
    page = page.replace('<input type="hidden" name="kind" value="WAITLIST">',
                        '<input type="hidden" name="kind" value="WAITLIST">' + _HONEYPOT, 1)
    if signed_in:
        page = page.replace('href="/login">Sign In</a>', 'href="/research">Open Workspace</a>', 1)
    if host in PUBLIC_HOSTS:
        page = page.replace('href="/login">Sign In</a>', f'href="{APP_ORIGIN}/login">Sign In</a>', 1)
    else:
        page = page.replace('<meta name="robots" content="index, follow, max-image-preview:large">',
                            '<meta name="robots" content="noindex, follow">', 1)
    return page


def _login_page(error: str = "", next_path: str = "") -> str:
    """The approved sign-in page. `next_path` rides along in a hidden field so a visitor who was sent here from a
    page they asked for lands back on it, including after a wrong password. The caller validates it."""
    alert = (
        f'<div class="mf-err" role="alert"><span class="mf-err-icon" aria-hidden="true">!</span><span>{escape(error)}</span></div>'
        if error else ""
    )
    page = (TEMPLATE_ROOT / "message-found-sign-in.html").read_text(encoding="utf-8").replace(
        "{{LOGIN_ERROR}}", alert
    )
    if next_path:
        page = page.replace(
            '<form id="mf-signin-form" method="post" action="/login">',
            '<form id="mf-signin-form" method="post" action="/login">'
            f'<input type="hidden" name="next" value="{escape(str(next_path), quote=True)}">', 1)
    return page


def _preview_notice(preview: Mapping[str, Any]) -> str:
    del preview
    return ""


def _library_page(
    projects: list[Mapping[str, Any]], user: Mapping[str, Any], csrf: str,
    preview: Mapping[str, Any] | None = None,
) -> str:
    del user, preview
    completed = [p for p in projects if str(p["status"]) in {"COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL"}]
    head = f'''<div class="library-head"><div><div class="eyebrow">Your Research</div><h1 data-completed-count>{len(completed)} completed {'project' if len(completed) == 1 else 'projects'}</h1><p class="lead">Open a completed project to review its findings, evidence and generated outputs.</p></div><button class="btn btn-secondary" type="button" data-manage-projects>Manage projects</button></div>'''
    if not projects:
        body = head + '<div class="card pad" style="max-width:620px"><h3 style="margin:0 0 8px;font-size:17px">No completed projects yet</h3><p class="lead" style="margin-bottom:18px">Completed projects appear here with their findings, evidence and generated outputs.</p><a class="btn btn-primary btn-full-m" href="/research/new">New Research</a></div>'
    else:
        cards = []
        for row in projects:
            when = "Just now" if _is_approved(row) else _date_label(str(row.get("updated_at", "")))
            project_id = escape(str(row['id']))
            count_label = "Analysed"
            analyzed = row.get("library_analyzed_count")
            analyzed_display = f"{int(analyzed):,}" if analyzed is not None else "—"
            destination = (
                "evidence" if row["status"] == "CANCELLED" and not row["finding_count"]
                and int(row["conversations_analyzed"] or 0) else "what-we-found"
            )
            cards.append(f'''<div class="proj-select-row" data-project-row><label class="proj-check"><input type="checkbox" name="project_id" value="{project_id}" data-project-check hidden><span class="sr">Select {escape(str(row['topic']))}</span></label><a class="proj-card" href="/research/{project_id}/{destination}"><span class="proj-id"><span class="proj-topic">{escape(str(row['topic']))}</span><span class="proj-sub">{escape(str(row['company_name']))}{(' · <span class="sr">Region: </span>' + escape(_shown_market(row['target_market']))) if _shown_market(row['target_market']) else ''}</span></span><span class="proj-nums"><span class="proj-num"><span class="stat-k">Requested</span><span class="stat-v">{int(row['requested_depth']):,}</span></span><span class="proj-num"><span class="stat-k">{count_label}</span><span class="stat-v">{analyzed_display}</span></span><span class="proj-num"><span class="stat-k">Findings</span><span class="stat-v">{int(row['finding_count']):,}</span></span></span><span class="proj-end"><span class="proj-open">Open</span><span class="proj-when">{escape(when)}</span></span></a></div>''')
        bar = '''<div class="manage-bar" data-manage-bar hidden><strong data-selected-count>0 projects selected</strong><div class="manage-actions"><button class="btn-sm" type="button" data-select-all>Select all</button><button class="btn btn-danger btn-sm" type="submit" data-delete-selected disabled>Delete selected</button><button class="btn btn-secondary btn-sm" type="button" data-cancel-manage>Cancel</button></div></div>'''
        body = head + f'<form method="post" action="/research/manage/delete" data-project-manager><input type="hidden" name="csrf_token" value="{escape(csrf)}">{bar}<div class="proj-list">' + "".join(cards) + "</div></form>"
    return _layout("Your Research", body, csrf=csrf, active="library")


def _new_research_page(
    csrf: str, error: str = "", *, preview: Mapping[str, Any] | None = None,
    user: Mapping[str, Any] | None = None, founder: Mapping[str, Any] | None = None,
    values: Mapping[str, str] | None = None,
) -> str:
    del preview
    import uuid
    submission_id=uuid.uuid4().hex
    product=bool(founder and founder.get("version")=="private-owner-v1")
    diagnostic=bool(founder and user and user.get("role")=="ADMIN" and not product)
    alert = (
        '<div class="notice notice-err" role="alert">'
        f'<strong>Check your research setup</strong><span>{escape(error)}</span></div>'
        if error else ""
    )
    cards = []
    # Owner product: approved 500 / 1,000 / 2,000 with 500 default (2026-09-14). Credit and time
    # copy is FOUNDER-SELECTED DEMO ESTIMATE copy (Rafiq, 2026-09-14), not measured performance and
    # not linked to API budgets or billing. Measured reference: the first fresh 500 run reached its
    # target in ~42.6 min and completed research in ~46.7 min (prj_6b0e8b1b204b4097aa35).
    options = ((
        (500, "Focused research", "One clear market question", 40, "45 min"),
        (1000, "Broader coverage", "A wider range of experiences", 74, "60 min"),
        (2000, "Deepest coverage", "The most thorough coverage", 148, "90 min"),
    ) if product else (
        (1000, "Focused research", "One clear market question", 40, "20–30 min"),
        (2000, "Broader coverage", "A wider range of experiences", 74, "40–55 min"),
        (3000, "Deepest coverage", "The most thorough coverage", 108, "60–80 min"),
    ))
    default_depth = options[0][0]
    for depth, title, description, credits, duration in options:
        checked = ' aria-checked="true"' if depth == default_depth else ' aria-checked="false"'
        cards.append(
            f'<label class="depth-card" role="radio" tabindex="{0 if depth == default_depth else -1}"{checked} data-depth-card '
            f'data-depth-detail="{f"{credits} credits · {duration} · " if credits else ""}Sources: X and YouTube">'
            f'<input type="radio" name="depth" value="{depth}" class="sr" data-depth-input '
            f'{"checked" if depth == default_depth else ""}>'
            f'<span class="depth-top"><span class="radio"></span>'
            f'<span class="depth-n">{depth:,}</span></span>'
            f'<span class="depth-sub">{"conversations screened" if product else "public conversations"}</span>'
            f'<span class="depth-t">{title}</span>'
            f'<span class="depth-d">{description}</span>'
            f'<span class="depth-meta">{f"{credits} credits · {duration}" if credits else "—"}</span></label>'
        )
    if diagnostic:
        cards=[
            '<label class="depth-card" role="radio" tabindex="0" aria-checked="true">'
            '<input type="radio" name="depth" value="150" class="sr" checked>'
            '<span class="depth-top"><span class="radio"></span>'
            '<span class="depth-n">150</span></span>'
            '<span class="depth-sub">screened conversations</span>'
            '<span class="depth-t">Founder test</span>'
            '<span class="depth-d">Bounded research</span>'
            '<span class="depth-meta">60 YouTube · 90 X</span></label>'
        ]
    body = (
        '<div class="request-shell"><div class="eyebrow">New Research</div>'
        '<h1>How does your audience describe the problem?</h1>'
        '<p class="lead" style="margin-bottom:16px;max-width:600px">Define your company, '
        'topic and market. We’ll analyse relevant public conversations and surface the recurring '
        f'experiences behind them.</p>{alert}<form class="card request-card" method="post" data-depth-form '
        f'action="/research/new"><input type="hidden" name="csrf_token" value="{escape(csrf)}">'
        '<div class="field"><label for="f-company">Company or brand</label>'
        '<input id="f-company" name="company_name" value="Demo Financial Services Company" '
        'autocomplete="organization" required><div class="help">Adds business context without '
        'narrowing discovery.</div></div><div class="request-fields-row">'
        '<div class="field"><label for="f-topic">Topic</label><input id="f-topic" '
        'name="topic" value="Financial freedom" required><div class="help">Describe the problem '
        'in 4–15 words.</div></div><div class="field"><label for="f-region">Region</label>'
        '<input id="f-region" name="target_market" value="India" required><div class="help">'
        'Choose one market to research.</div></div></div><fieldset class="field" '
        'style="margin-top:6px;margin-bottom:16px;border:0;padding:0"><legend>Research Depth</legend>'
        f'<div class="depth" role="radiogroup" aria-label="Research Depth">{"".join(cards)}</div>'
        '</fieldset><div class="estimate" data-depth-summary>40 credits · 20–30 min '
        '· Sources: X and YouTube</div><button type="submit" class="btn btn-primary" '
        'style="width:100%">Start Audience Research</button></form></div>'
    )
    if diagnostic:
        body=body.replace('</form>', f'<input type="hidden" name="submission_id" value="{submission_id}"></form>', 1)
        body=body.replace('value="Demo Financial Services Company"','value=""').replace('value="Financial freedom"','value=""').replace('value="India"','value=""')
        body=body.replace('data-depth-form','').replace('data-depth-summary','')
        body=body.replace('40 credits · 20–30 min · Sources: X and YouTube','Founder-only 150-screen test · requires separate one-run authorization')
    if product:
        body=body.replace('depth-sub">public conversations','depth-sub">conversations')
        # Region is not collected for new research; Topic takes the full row.
        body=body.replace('Define your company, topic and market.','Define your company and topic.')
        body=body.replace('<div class="request-fields-row"><div class="field"><label for="f-topic">','<div class="field"><label for="f-topic">',1)
        body=body.replace('in 4–15 words.</div></div><div class="field"><label for="f-region">Region</label>'
            '<input id="f-region" name="target_market" value="India" required><div class="help">'
            'Choose one market to research.</div></div></div>','in 4–15 words.</div></div>',1)
        body=body.replace('data-depth-summary>40 credits · 20–30 min · Sources: X and YouTube','data-depth-summary>40 credits · 45 min · Sources: X and YouTube',1)
        # Optional company website beside Company name (2026-09-15), existing field/row/help/invalid styles only.
        from .company_website import ERROR as WEBSITE_ERROR
        values = values or {}
        website_error = error == WEBSITE_ERROR
        company_field = ('<div class="field"><label for="f-company">Company or brand</label>'
            '<input id="f-company" name="company_name" value="Demo Financial Services Company" '
            'autocomplete="organization" required><div class="help">Adds business context without '
            'narrowing discovery.</div></div>')
        website_field = ('<div class="field"><label for="f-website">Company website '
            '<span style="font-weight:400;color:var(--muted)">(optional)</span></label>'
            f'<input id="f-website" name="company_website" value="{escape(str(values.get("company_website", "")), quote=True)}" '
            'inputmode="url" autocomplete="url" spellcheck="false" aria-describedby="f-website-help'
            + (' f-website-error" aria-invalid="true"' if website_error else '"') + '>'
            '<div class="help" id="f-website-help">E.g. amura.ai or https://amura.ai</div>'
            + (f'<div class="help" id="f-website-error" role="alert" style="color:var(--err)">{escape(error)}</div>' if website_error else '')
            + '</div>')
        body=body.replace(company_field,'<div class="request-fields-row">'+company_field+website_field+'</div>',1)
        # A fresh form starts blank (L50, 2026-09-17); after a validation error it keeps exactly what was entered.
        body=body.replace('value="Demo Financial Services Company"',f'value="{escape(str(values.get("company_name", "")), quote=True)}"',1)
        body=body.replace('value="Financial freedom"',f'value="{escape(str(values.get("topic", "")), quote=True)}"',1)
        if website_error:
            # The message sits beside the field instead of in the page alert.
            body=body.replace(alert,'',1)
        body=body.replace('</form>',f'<input type="hidden" name="submission_id" value="{submission_id}"></form>',1)
    if founder and founder.get("version")=="standing-owner-v1":
        body=body.replace("requires separate one-run authorization", "subject to the owner’s approved operating policy")
    return _layout("New Research", body, csrf=csrf, active="new", center=True)


def _project_page(
    project: Mapping[str, Any], csrf: str, *, section: str = "what-we-found",
    preview: Mapping[str, Any] | None = None,
    query: Mapping[str, list[str]] | None = None,
    submitted: Mapping[str, Any] | None = None, error: str = "",
) -> str:
    del preview
    findings = list(project.get("findings", []))
    terminal = str(project.get("status", "")) in TRUSTWORTHY_TERMINAL_STATES | {"FAILED", "CANCELLED", "RESUMABLE"}
    replay_input=bool(project.get('saved_demo') and (query or {}).get('saved_output',[''])[-1]!='1')
    if replay_input:query=dict(query or {},state=['input'])
    output_type = {"messaging-gap":"LANGUAGE_GAP", "language-gap":"LANGUAGE_GAP", "hooks":"HOOK", "marketing-brief":"MARKETING_BRIEF"}.get(section)
    saved = _latest_live(project, output_type) if output_type else None
    if terminal and saved and saved.get("status") == "SUCCEEDED" and not _reached_trustworthy_outcome(project):
        renderer = {"LANGUAGE_GAP":_language_gap, "HOOK":_hooks, "MARKETING_BRIEF":_marketing_brief}[output_type]
        body, center = renderer(project, csrf, query={}), False
    elif section == "evidence" and terminal:
        body, center = _evidence_library(project, query=query), False
    elif terminal and not findings and project.get("recovery_ready"):
        # A safely recoverable preparation failure remains the same project and
        # needs its deliberate Resume action; never route it to a new submission.
        body, center = _progress_view(project, csrf), True
    elif terminal and not findings:
        reason = _progress_state(project)[1] if project.get("status") in {"FAILED", "CANCELLED", "RESUMABLE"} else "No supported recurring insights were produced."
        has_records = bool(project.get("conversations_analyzed", 0) or project.get("evidence") or project.get("screened_evidence"))
        notice_title = "Saved research available" if has_records else "Research stopped before analysis"
        record_notice = " Saved conversations remain available in Evidence. " if has_records else " No conversations have been analysed. "
        body = (_project_header(project, section) +
                '<div class="notice notice-warn" role="status"><strong>' + notice_title + '</strong>' +
                '<span>' + escape(reason) + record_notice +
                'Messaging Gap, Hooks and Marketing Brief require supported findings.</span></div>' +
                f'<a class="btn btn-secondary" href="/research/{escape(str(project["id"]))}/evidence?scope=all">Open Evidence</a>')
        center = False
    elif terminal and findings and section == "what-we-found":
        body, center = _findings(project, findings, query=query), False
    elif not findings or not _reached_trustworthy_outcome(project):
        body, center = _progress_view(project, csrf), True
    elif section in {"messaging-gap", "language-gap"}:
        body, center = _language_gap(project, csrf, query=query, submitted=submitted, error=error), False
    elif section == "hooks":
        body, center = _hooks(project, csrf, query=query), False
    elif section == "marketing-brief":
        body, center = _marketing_brief(project, csrf, query=query), False
    elif section == "evidence":
        body, center = _evidence_library(project, query=query), False
    else:
        body, center = _findings(project, findings, query=query), False
    if replay_input and section in {'messaging-gap','hooks','marketing-brief'}:
        from .saved_demo import lock_inputs
        body=lock_inputs(body)
    return _layout(str(project["topic"]), body, csrf=csrf, center=center)


#: Terminal project states that represent research the product can stand behind.
#: Unsuccessful terminal states expose saved evidence without changing their verdict.
#: Only trustworthy findings enable new downstream generation.
#: See docs/MESSAGE_FOUND_PROGRESS_AND_TERMINAL_STATES_V1_2026-09-07.md.
TRUSTWORTHY_TERMINAL_STATES = frozenset({"COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL"})


def _reached_trustworthy_outcome(project: Mapping[str, Any]) -> bool:
    """Return true only for a successful terminal outcome eligible for Findings."""
    return str(project.get("status", "")) in TRUSTWORTHY_TERMINAL_STATES


def _has_persisted_coverage_gap(project: Mapping[str, Any]) -> bool:
    """Return true only for a persisted source-level partial-coverage outcome."""
    if str(project.get("status", "")) != "COMPLETED_PARTIAL":
        return False
    jobs = project.get("jobs") or []
    return any(
        str(job.get("status", "")) == "EXHAUSTED_PARTIAL"
        and bool(str(job.get("exhaustion_reason", "")))
        for job in jobs
    )


def _state_notice(project: Mapping[str, Any]) -> str:
    """Explain exceptional run states without disclaiming completed research."""
    status = str(project.get("status", ""))
    company = project.get("company_understanding") or {}
    company_notice = ""
    if company.get("status") in {"AMBIGUOUS", "UNAVAILABLE"}:
        detail = str(company.get("notice") or
                     "Company-specific facts were not established; research continued from the topic and market.")
        company_notice = (f'<div class="notice notice-warn" role="status"><strong>'
                          f'Company context not confirmed</strong><span>{escape(detail)} '
                          f'No unsupported company-specific claims are used.</span></div>')
    if status == "COMPLETED_PARTIAL" and _has_persisted_coverage_gap(project):
        analyzed = int(project.get("conversations_analyzed", 0))
        requested = int(project.get("requested_depth", 0))
        reasons = [str(job.get("exhaustion_reason", "")) for job in project.get("jobs", [])
                   if job.get("status") == "EXHAUSTED_PARTIAL"]
        classification_limit = any(reason.startswith("calibration ") and
                                   "_classification budget exhausted" in reason for reason in reasons)
        heading = "Research limit reached" if classification_limit else "Partial research available"
        reason_text = ("Another classification batch could not fit within this run’s budget. "
                       if classification_limit else "Collection stopped before the requested target was reached. ")
        unit = "conversations screened" if project.get("depth_contract") else "audience experiences" if project.get("qualification_measures") is not None else "analysed conversations"
        count_text = (f'This project screened {analyzed:,} public conversations against the target of {requested:,}. '
                      if project.get('depth_contract') else f'This project retained {analyzed:,} {unit} against the target of {requested:,}. ')
        return company_notice + (
            f'<div class="notice notice-warn" role="status"><strong>{heading}</strong>'
            f'<span>{reason_text}{count_text}Saved findings and evidence remain available.</span></div>'
        )
    if status in {"FAILED", "RESUMABLE", "CANCELLED"} and project.get("findings"):
        # A run that stopped keeps its saved findings, and the page must say so plainly: findings alone would read as
        # finished research (2026-09-16). Routing is unchanged; this is the same notice component and existing copy.
        from .recovery import MESSAGES, operational_message, terminal_reason
        if status == "CANCELLED":
            reason = "Research was cancelled before it finished."
        elif status == "RESUMABLE":
            reason = operational_message(project) or "Research was interrupted. Your last confirmed progress is saved."
        else:
            reason = operational_message(project) or MESSAGES[terminal_reason(project)]
        analyzed = int(project.get("conversations_analyzed", 0) or 0)
        return company_notice + (
            '<div class="notice notice-warn" role="status"><strong>Research stopped before it finished</strong>'
            f'<span>{escape(reason)} The findings and evidence below come only from the '
            f'{analyzed:,} conversations screened before it stopped.</span></div>'
        )
    return company_notice


def _dotted_line(message: str, dots: bool) -> str:
    """The animated dots continue the sentence they follow, as the warm-up line already reads. A message that ends in
    a full stop would otherwise show "...shortly." then a gap then the moving dots, so that one closing full stop is
    dropped while the dots run. Punctuation between sentences, and any other ending, are left as written."""
    text = str(message)
    return text[:-1] if dots and text.endswith(".") and not text.endswith("..") else text


#: Shown until the first conversation is admitted. The cycling dots beside it carry
#: the sense of activity, so the words themselves never have to claim that a step
#: finished. It does not rotate.
WARMUP_LINE = "Warming up the engine"

#: The approved running copy, shown from the first confirmed admission onwards.
RUNNING_LINE = ("This takes a little while. Grab a coffee or watch something short. "
                "We’ll keep working. Check back shortly.")

#: Live research after screening: the combined corpus is frozen and findings are being written, then
#: (for new runs) saved records are checked against the saved findings. Same notice slot, no new panel.
SYNTHESIS_LINE = "We’ve finished screening your conversations. Now we’re bringing the findings together."
SUPPORT_CHECK_LINE = ("We’ve finished screening your conversations. Now we’re checking which conversations "
                      "support each finding.")

#: Statuses whose message is operational: something the user may need to act on.
#: These always replace the illustration and the line rather than sitting beside them.
OPERATIONAL_KINDS = frozenset({"slowdown", "stopping", "interrupted", "analysis", "cancelled", "failed"})

TERMINAL_COMPLETE = frozenset({"COMPLETED", "COMPLETED_PARTIAL", "COMPLETED_LIMITED"})


#: How the six-stage schedule the deterministic demonstration replays maps onto the
#: five user-visible stages. The demonstration keeps its own approved timings; only
#: its two trailing stages collapse, because adaptive top-up is no longer shown.
_LEGACY_STAGE_TO_DISPLAY = {1: 1, 2: 2, 3: 3, 4: 4, 5: 4, 6: 5}


def _reached_stages(project: Mapping[str, Any]) -> set[int]:
    """Every stage this run actually visited.

    A live run is read from its execution ledger, which is the only record that
    proves work happened. A demonstration or frozen replay writes no such events and
    advances `current_stage` directly, so it falls back to that — without the
    fallback the approved demonstration would sit on Stage 1 for its whole run.
    """
    reached = {int(stage) for stage in (project.get("execution_stages") or [])}
    # A demonstration or frozen replay advances `current_stage` directly. It writes at most the plan event, so the
    # ledger alone would pin it to Stage 1 for the whole run (2026-09-16): its own stage counter is the record. A live
    # run is never read this way — its ledger wins.
    if not reached or str(project.get("execution_mode", "")) == "DEMO" or project.get("saved_demo"):
        current = _LEGACY_STAGE_TO_DISPLAY.get(
            int(project.get("current_stage", 1) or 1), LAST_STAGE)
        reached |= set(range(1, max(1, current) + 1))
    if str(project.get("status", "")) in TERMINAL_COMPLETE:
        reached.add(LAST_STAGE)
    return reached or {1}


def _display_stage(project: Mapping[str, Any]) -> int:
    """The furthest stage this run has actually reached.

    Read from the ledger high-water mark rather than `current_stage`, which is the
    minimum `stage_seq` across active jobs and moves only when evidence commits — so
    a slow source used to pin the whole project to Stage 1 while the other source was
    already reading conversations. A run that has finished is at the last stage
    whatever its event history looks like.
    """
    return max(1, max(_reached_stages(project), default=1))


def _settled(project: Mapping[str, Any]) -> bool:
    """Whether the first confirmed admission has landed.

    This is the illustration's settle trigger, and it is deliberately the same
    confirmed-evidence count the user is reading — not a timer.
    """
    return int(project.get("conversations_analyzed", 0) or 0) > 0


def _progress_state(project: Mapping[str, Any]) -> tuple[str, str]:
    status = str(project.get("status", ""))
    jobs = list(project.get("jobs") or [])
    synthesis = project.get("synthesis") or {}
    if status == "CANCEL_REQUESTED":
        return (
            "stopping",
            "Stopping research. Finishing the current safe batch; confirmed progress will remain saved.",
        )
    if status in {"RUNNING", "QUEUED", "SYNTHESIZING"}:
        slowing = any(
            bool(job.get("retryable")) or any(
                marker in str(job.get("terminal_error", "")).casefold()
                for marker in ("429", "503", "overload", "slow", "retry")
            ) for job in jobs
        )
        if slowing:
            # V1 performs no automatic paid-provider retry, so this must not promise one.
            return "slowdown", "A source is taking longer than expected. Research is still running."
        if status == "SYNTHESIZING" and project.get("execution_mode") == "LIVE_VALIDATION":
            # Findings are saved before the support check starts, so saved findings mean the check is active.
            return "running", (SUPPORT_CHECK_LINE if project.get("findings") else SYNTHESIS_LINE)
        # The same trigger the dots use: before the first confirmed admission the
        # warm-up line stands, and the approved running copy takes over for good.
        return "running", (RUNNING_LINE if _settled(project) else WARMUP_LINE)
    if status == "RESUMABLE":
        from .recovery import operational_message
        operational=operational_message(project)
        if operational:return "interrupted", operational
        if str(synthesis.get("status", "")) == "RESUMABLE":
            return "analysis", "Conversation collection is complete, but analysis could not finish."
        return "interrupted", "Research was interrupted. Your last confirmed progress is saved."
    if status == "CANCELLED":
        return "cancelled", "Research cancelled"
    if status == "FAILED":
        from .recovery import terminal_reason, MESSAGES, operational_message
        return "failed", operational_message(project) or MESSAGES[terminal_reason(project)]
    return "running", RUNNING_LINE


#: Stored for new research since country selection was removed (2026-09-14). A placeholder, not a market: never shown.
NO_COUNTRY_MARKET = "Not country-specific"


def _shown_market(value: Any) -> str:
    """The stored market to display, or "" for the country-free placeholder. Real historical markets stay visible."""
    text = str(value or "").strip()
    return "" if text.casefold() == NO_COUNTRY_MARKET.casefold() else text


def _project_header(project: Mapping[str, Any], active: str, *, show_tabs: bool = True) -> str:
    tabs = (("what-we-found", "Findings"), ("evidence", "Evidence"), ("messaging-gap", "Messaging Gap"), ("hooks", "Hooks"), ("marketing-brief", "Marketing Brief"))
    links = "".join(
        f'<a class="ptab" role="tab" aria-selected="{"true" if slug == active else "false"}" href="/research/{escape(str(project["id"]))}/{slug}">{label}</a>'
        for slug, label in tabs
    )
    tabs_html = f'<div class="ptabs" role="tablist" aria-label="Project sections">{links}</div>' if show_tabs else ""
    header_count_label = ("Conversations screened" if project.get("depth_contract") else "Audience experiences"
                          if project.get("qualification_measures") is not None else "Conversations analysed")
    market = _shown_market(project.get("target_market"))
    market_cell = f'<div class="ctx-cell"><span class="ctx-k">Market</span><span class="ctx-v">{escape(market)}</span></div>' if market else ""
    return f'''<a class="ctx-back" href="/research">← Your Research</a><div class="ctx-strip{'' if market else ' ctx-no-market'}"><h1 class="sr-only">{escape(str(project['topic']))}</h1><div class="ctx-cell"><span class="ctx-k">Topic</span><span class="ctx-v">{escape(str(project['topic']))}</span></div><div class="ctx-cell"><span class="ctx-k">Company</span><span class="ctx-v">{escape(str(project['company_name']))}</span></div>{market_cell}<div class="ctx-cell"><span class="ctx-k">{header_count_label}</span><span class="ctx-v" data-progress-header-analyzed>{int(project['conversations_analyzed']):,}</span></div></div>{tabs_html}'''


def _progress_view(project: Mapping[str, Any], csrf: str) -> str:
    stage = _display_stage(project)
    stage_labels = {
        1: "Understanding your topic",
        2: "Finding relevant conversations",
        3: "Reading audience conversations",
        4: "Spotting real experiences",
        5: "Finding what repeats",
    }
    reached = _reached_stages(project)
    cancelled = str(project.get("status", "")) == "CANCELLED"
    stages = []
    for index, label in stage_labels.items():
        # Done means visited AND behind us. A stage the run skipped stays plain
        # rather than showing a tick for work that never happened.
        done = index < stage and index in reached
        cls = "stage done" if done else "stage stopped" if cancelled and index == stage else "stage now" if index == stage else "stage"
        stages.append(f'<div class="{cls}" data-progress-stage="{index}"><span class="stage-n">{"✓" if done else index}</span><span class="stage-t">{escape(label)}</span></div>')
    count_label = "Conversations screened" if project.get("depth_contract") else "Audience experiences" if project.get("qualification_measures") is not None else "Conversations analysed"
    analyzed, requested = int(project["conversations_analyzed"]), int(project["requested_depth"])
    pct = min(100, round(100 * analyzed / requested))
    eta_seconds = _target_completion_eta(project)
    state_kind, status_message = _progress_state(project)
    # Before the first confirmed admission nothing measurable exists: no percentage
    # and no ETA, and the bar stays an inert track rather than a 0% fill, because a
    # number that appears and then vanishes is worse than none. The illustration
    # occupies the status box until that admission lands, then settles for good.
    settled = _settled(project)
    operational = state_kind in OPERATIONAL_KINDS
    if state_kind in {"stopping", "interrupted", "analysis", "cancelled", "failed"}:
        estimate = ""
    elif eta_seconds is None:
        # No throughput observed yet, so no estimate can be computed. Render
        # nothing rather than a figure the run has not earned; the slot keeps
        # its reserved height so the line appears without shifting the layout.
        estimate = ""
    else:
        eta_minutes = max(1, round(int(eta_seconds) / 60))
        eta_unit = "minute" if eta_minutes == 1 else "minutes"
        estimate = f"Estimated {eta_minutes} {eta_unit} remaining"
    controls = ""
    if project["status"] in {"RUNNING", "QUEUED", "SYNTHESIZING"}:
        controls = f'<form method="post" action="/research/{project["id"]}/cancel" data-cancel-research><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="btn btn-secondary btn-full-m">Cancel research</button></form>'
    elif project["status"] == "RESUMABLE":
        label = "Retry analysis" if state_kind == "analysis" else "Resume/Retry"
        controls = f'<div class="progress-actions"><form method="post" action="/research/{project["id"]}/resume"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="btn btn-primary">{label}</button></form><a class="btn btn-secondary" href="/research">Back to Your Research</a></div>'
    elif project["status"] == "CANCELLED":
        controls = '<div class="progress-actions"><a class="btn btn-primary" href="/research/new">Start again</a><a class="btn btn-secondary" href="/research">Back to Your Research</a></div>'
    elif project["status"] == "FAILED":
        controls = '<div class="progress-actions"><a class="btn btn-primary" href="/research/new">Retry</a><a class="btn btn-secondary" href="/research">Back to Your Research</a></div>'
    if (project.get("grant_consumed") and project["status"] in {"FAILED", "RESUMABLE", "CANCELLED"}
            and not (project["status"]=="RESUMABLE" and project.get("recovery_ready"))):
        controls = '<div class="progress-actions"><a class="btn btn-secondary" href="/research">Back to Your Research</a></div>'
    active = project["status"] in {"RUNNING", "QUEUED", "SYNTHESIZING", "CANCEL_REQUESTED"}
    # Three dots cycling like a typing indicator. The first dot is always present so the line never changes width.
    # Demo/replay: warm-up only (approved). Live owner runs (2026-09-15, authorised): kept while research is active
    # (warm-up, screening, synthesis, support check) and dropped on any operational or terminal state.
    show_dots, target_reached = _progress_activity(project)
    dots = ('<span class="dots" data-progress-dots aria-hidden="true">'
            '<i>.</i><i>.</i><i>.</i></span>') if show_dots else ""
    if cancelled:
        if analyzed:
            cancelled_support = (
                f"{analyzed:,} saved conversations remain available. "
                "You can still review the partial evidence and any findings collected before the stop."
            )
        else:
            cancelled_support = "No conversations had been saved before the research stopped."
        status_content = (
            f'<strong>{escape(status_message)}</strong>'
            f'<span>{escape(cancelled_support)}</span>'
        )
        now_kicker = "Stopped"
        now_message = f"Stopped at {stage_labels[stage].lower()}"
    elif state_kind == "stopping":
        status_content = escape(status_message)
        now_kicker = "Stopping"
        now_message = "Finishing the current safe batch"
    else:
        status_content = f"{escape(_dotted_line(status_message, bool(dots)))}{dots}"
        now_kicker = "Now"
        now_message = PROGRESS_NOW.get(stage, PROGRESS_NOW[1])
    return f'''<div class="prog-shell" data-progress-active="{'true' if active else 'false'}" data-progress-endpoint="/api/research/{escape(str(project['id']))}/progress">{_project_header(project, 'progress', show_tabs=False)}<div class="card progress-card"><div class="prog"><div class="prog-left"><div class="prog-n"><span class="prog-num" data-progress-analyzed>{analyzed:,}</span><span class="prog-of">of <span data-progress-depth>{requested:,}</span></span></div><div class="prog-copy">{count_label}</div><div class="bar{'' if settled else ' planning'}"><div data-progress-bar style="width:{pct if settled else 0}%"></div></div><div class="progress-eta" data-progress-eta>{escape(estimate) if settled else ""}</div><div class="progress-status status-{state_kind}" data-progress-status{' data-operational' if operational else ''}{' data-warmup' if dots and not settled else ''}{' data-target-reached' if target_reached else ''}><div data-progress-message>{status_content}</div></div>{controls}</div><div class="prog-stages"><div class="progress-kicker">Stages</div>{''.join(stages)}<div class="progress-now"><div class="progress-kicker">{now_kicker}</div><div data-progress-stage-label>{escape(now_message)}</div></div></div></div></div></div>'''


_SHARE_URL = re.compile(r"\s*\(?\d*\)?\s*https?://\S+", re.IGNORECASE)
_ISO_TIMESTAMP = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ]")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display_excerpt(text: str) -> str:
    """Presentation-only excerpt: drop trailing share URLs and collapse whitespace.

    The stored verbatim evidence is never rewritten. Evidence, downloads and the
    Original source link continue to expose the complete original record.
    """
    cleaned = _SHARE_URL.sub("", text).strip()
    cleaned = " ".join(cleaned.split())
    return cleaned or " ".join(text.split())


def _display_date(value: str) -> str:
    """Render a stored timestamp in the approved `14 Jun 2026` form when possible."""
    match = _ISO_TIMESTAMP.match(value.strip())
    if not match:
        return value.strip()
    year, month, day = (int(part) for part in match.groups())
    if not 1 <= month <= 12:
        return value.strip()
    return f"{day} {_MONTHS[month - 1]} {year}"


def _display_evidence_id(value: str) -> str:
    """Shorten a long stored evidence identifier for the approved compact chip."""
    value = value.strip()
    if len(value) <= 18 or "-" not in value:
        return value
    prefix, _, suffix = value.partition("-")
    return f"{prefix}-{suffix[:8]}"


def _finding_ordinals(
    project: Mapping[str, Any], generation: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Map opaque stored finding IDs to stable presentation ordinals."""
    ordinals = {
        str(row["id"]): int(row["ordinal"])
        for row in project.get("findings", [])
        if row.get("id") and row.get("ordinal") is not None
    }
    for row in (generation or {}).get("findings", []):
        if row.get("id") and row.get("ordinal") is not None:
            ordinals[str(row["id"])] = int(row["ordinal"])
    return ordinals


def _support_references(
    project: Mapping[str, Any], finding_ids: list[str], evidence_ids: list[str],
    generation: Mapping[str, Any] | None = None,
) -> str:
    """Render saved Finding references; Evidence IDs remain stored, not displayed."""
    del evidence_ids
    ordinals = _finding_ordinals(project, generation)
    findings = list(dict.fromkeys(
        ordinals[value] for value in map(str, finding_ids) if value in ordinals
    ))
    if not findings:
        return ""
    label = "Finding" if len(findings) == 1 else "Findings"
    links = ", ".join(
        f'<a href="/research/{escape(str(project["id"]))}/what-we-found?finding={ordinal:02d}#finding-{ordinal:02d}" '
        f'title="Open Finding {ordinal:02d}">{ordinal:02d}</a>'
        for ordinal in findings
    )
    plain = ", ".join(f"{ordinal:02d}" for ordinal in findings)
    return (
        '<span class="support-refs">'
        f'<span class="support-web">{label} {links}</span>'
        f'<span class="support-print">{label} {plain}</span>'
        '</span>'
    )


def _finding_href(project_id: str, ordinal: int) -> str:
    return escape(
        f"/research/{project_id}/what-we-found?finding={ordinal:02d}#finding-{ordinal:02d}",
        quote=True,
    )


def _exact_evidence_href(project_id: str, evidence_ids: list[str]) -> str:
    """Link an output directly to its exact stored evidence set."""
    exact_ids = list(dict.fromkeys(
        evidence_id.strip() for evidence_id in map(str, evidence_ids)
        if evidence_id.strip()
    ))
    query = urlencode({"scope": "all", "q": ", ".join(exact_ids)})
    return escape(f"/research/{project_id}/evidence?{query}", quote=True)


def _findings(
    project: Mapping[str, Any], findings: list[Mapping[str, Any]],
    query: Mapping[str, list[str]] | None = None,
) -> str:
    requested = (query or {}).get("finding", [""])[-1]
    try:
        target = int(requested)
    except (TypeError, ValueError):
        target = 0
    available = {int(row.get("ordinal", index)) for index, row in enumerate(findings, 1)}
    if target not in available:
        target = 0
    cards = []
    canonical = _is_approved(project)
    for index, row in enumerate(findings, 1):
        ordinal = int(row.get("ordinal", index))
        spec = APPROVED["findings"][index - 1] if canonical and index <= len(APPROVED["findings"]) else None
        title = spec["t"] if spec else row["title"]
        summary = spec["d"] if spec else row["summary"]
        implication = spec["implication"] if spec else row.get("tension", "")
        evidence = list(row.get("evidence", []))
        quote_html = []
        for quote_index, quote in enumerate((spec["quotes"] if spec else evidence[:3])):
            if spec:
                text, meta = quote["text"], quote["meta"]
                evidence_id = meta.split("Evidence ")[-1]
                href = f"https://example.invalid/{evidence_id}"
                facts = "".join(f"<span>{escape(part)}</span>" for part in meta.split(" · "))
            else:
                text, evidence_id, href = quote["verbatim_text"], quote["evidence_id"], _safe_url(str(quote["source_url"]))
                # Display only: strip trailing share links so the curated excerpt reads as
                # audience language. The stored verbatim record is never modified, and the
                # canonical source stays reachable through the Original source link.
                text = _display_excerpt(str(text))
                facts = f'<span>{escape(_platform_label(str(quote["platform"])))}</span><span>{escape(_display_date(str(quote.get("source_timestamp", ""))))}</span><span>Evidence {escape(_display_evidence_id(str(evidence_id)))}</span>'
            quote_html.append(f'<div class="quote"><p class="quote-text" data-clamp>{escape(str(text))}</p><button type="button" class="quote-more" data-clamp-toggle aria-expanded="false" hidden>Read more</button><div class="quote-meta"><span class="quote-facts">{facts}</span><a href="{escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">Original source ↗</a></div></div>')
        open_card = target == ordinal or (not target and index == 1)
        # Active-support policy L5g: a reviewed finding below the recurrence rule keeps its wording and saved outputs,
        # shows this status and is not offered for new generation.
        insufficient = not spec and not active_support.eligible(row)
        status_line = (f'<span class="f-desc" style="margin-top:6px;font-weight:600;color:var(--warn)">{escape(active_support.INSUFFICIENT_LABEL)}</span>'
                       if insufficient else "")
        hook_action = ("" if insufficient else
                       f'<a class="btn btn-secondary btn-sm" href="/research/{project["id"]}/hooks?state=input&finding={ordinal:02d}">Create Hook</a>')
        cards.append(f'''<details id="finding-{ordinal:02d}" class="finding{' alt' if index % 2 == 0 else ''}" {'open' if open_card else ''}><summary class="f-btn"><span class="f-lead"><span class="f-n">{ordinal:02d}</span><span class="f-txt"><span class="f-title">{escape(str(title))}</span><span class="f-desc">{escape(str(summary))}</span>{status_line}</span></span><span class="f-sign" aria-hidden="true"></span></summary><div class="f-body"><div class="f-split"><div class="f-main"><div class="lang-panel"><div class="lang-k">Exact audience language</div>{''.join(quote_html)}</div></div><div class="f-side"><div style="padding:16px 18px;background:var(--ink);border-radius:12px"><div style="font-size:11px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#7FB8AF;margin-bottom:8px">Strategic implication</div><p style="margin:0;font-size:15.5px;line-height:1.55;color:#fff">{escape(str(implication))}</p></div><div class="f-acts"><a class="btn btn-secondary btn-sm" href="/research/{project['id']}/evidence?finding=Finding+{ordinal:02d}">See Evidence</a>{hook_action}</div></div></div></div></details>''')
    return f'''{_project_header(project, 'what-we-found')}{_state_notice(project)}<div style="margin-bottom:18px"><div class="eyebrow">Findings</div><h2>{len(findings)} audience {"insight" if len(findings) == 1 else "insights"}</h2><p class="lead" style="font-size:13.5px;color:var(--muted)">Recurring experiences surfaced from the conversations analysed.</p></div><div class="card f-list" role="region" aria-label="Findings">{''.join(cards)}</div>'''


def _evidence_library(project: Mapping[str, Any], query: Mapping[str, list[str]] | None = None) -> str:
    query = query or {}
    # Screened-depth projects (2026-09-15): three nested sets, Used in findings ⊆ Qualified experiences ⊆ All screened
    # conversations; opening Evidence without a scope shows Qualified experiences. The saved demo keeps its behaviour.
    screened_available = bool(project.get("screened_evidence")) and not _is_approved(project)
    default_scope = "all" if screened_available else ("used" if project.get("findings") else "all")
    scope = query.get("scope", [default_scope])[-1]
    if scope not in ({"used", "all", "screened"} if screened_available else {"used", "all"}):
        scope = "used"
    finding_filter = query.get("finding", ["all"])[-1]
    platform = query.get("platform", ["all"])[-1]
    q = query.get("q", [""])[-1]
    try:
        requested_page = int(query.get("page", ["1"])[-1])
    except (TypeError, ValueError):
        requested_page = 1
    rows = _approved_evidence(project)
    used_count = sum(bool(row.get("finding")) for row in rows)
    screened_rows = _screened_evidence(project) if screened_available else []
    pool = screened_rows if scope == "screened" else rows
    filtered = [row for row in pool if scope != "used" or row.get("finding")]
    if finding_filter != "all": filtered = [row for row in filtered if finding_filter in row.get("findings", [])]
    if platform != "all": filtered = [row for row in filtered if row.get("platform") == platform]
    if q:
        requested_ids = [part.strip().casefold() for part in q.split(",") if part.strip()]
        available_ids = {str(row["id"]).casefold() for row in pool}
        if requested_ids and all(value in available_ids for value in requested_ids):
            requested_id_set = set(requested_ids)
            filtered = [row for row in filtered if str(row["id"]).casefold() in requested_id_set]
        else:
            filtered = [row for row in filtered if q.casefold() in str(row["text"]).casefold() or q.casefold() in str(row["id"]).casefold()]
    per_page = 25
    page_count = max(1, ceil(len(filtered) / per_page))
    page = min(page_count, max(1, requested_page))
    start = (page - 1) * per_page
    visible = filtered[start:start + per_page]
    cards = []
    for index, row in enumerate(visible, start + 1):
        linked = ''.join(f'<span class="ev-tag link">{escape(label)}</span>' for label in row.get("findings", []))
        cards.append(f'''<div class="ev-row"><div class="ev-grid"><span class="ev-no">{index:02d}</span><div class="ev-body"><p class="ev-text">{escape(str(row['text']))}</p><div style="display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap"><div class="ev-tags"><span class="ev-tag mono">{escape(str(row['id']))}</span><span class="ev-tag">{escape(str(row['platform']))}</span><span class="ev-tag">{escape(str(row['date']))}</span>{linked}{('<span class="ev-tag">'+escape(row['eligibility'])+'</span>') if row.get('eligibility') else ''}</div><div style="display:flex;flex-wrap:wrap;gap:18px;align-items:center"><details class="analysis-detail"><summary>Analysis detail ▾</summary><p>{escape(str(row.get('basis', '')))}</p></details><a href="{escape(_safe_url(str(row['source_url'])), quote=True)}" target="_blank" rel="noopener noreferrer" style="font-size:13.5px;font-weight:600">Original source ↗</a></div></div></div></div></div>''')
    scope_used = " ".join(f'{k}="{v}"' for k, v in (("aria-selected", "true" if scope == "used" else "false"),))
    action = f"/research/{project['id']}/evidence"
    all_label = "Qualified experiences" if project.get("screened_evidence") else "Audience experiences" if project.get("qualification_measures") is not None else "All analysed conversations"
    screened_menu = (f'<a role="menuitem" href="/research/{project["id"]}/evidence.xlsx?scope=screened" style="display:block;padding:13px 16px;font-size:14px;color:var(--ink)">All screened conversations (.xlsx)</a>'
                     if screened_available else "")
    download = f'''<details style="position:relative;flex:none"><summary class="btn btn-secondary btn-sm" style="list-style:none">Download ▾</summary><div role="menu" style="position:absolute;right:0;top:calc(100% + 6px);z-index:30;min-width:284px;background:var(--surface);border:1px solid var(--hair);border-radius:10px;box-shadow:0 18px 44px -22px rgba(11,31,42,.34);overflow:hidden"><a role="menuitem" href="/research/{project['id']}/evidence.xlsx?scope=used" style="display:block;padding:13px 16px;font-size:14px;color:var(--ink);border-bottom:1px solid var(--line)">Used in findings (.xlsx)</a><a role="menuitem" href="/research/{project['id']}/evidence.xlsx?scope=all" style="display:block;padding:13px 16px;font-size:14px;color:var(--ink){';border-bottom:1px solid var(--line)' if screened_available else ''}">{all_label} (.xlsx)</a>{screened_menu}</div></details>'''
    finding_context = ""
    finding_input = ""
    scope_suffix = ""
    if finding_filter != "all":
        finding_context = (
            f'<p style="margin:0 0 18px;font-size:14px">Supporting evidence for '
            f'<strong>{escape(finding_filter)}</strong> · '
            f'<a href="{action}?scope={escape(scope)}">Clear finding scope</a></p>'
        )
        finding_input = f'<input type="hidden" name="finding" value="{escape(finding_filter, quote=True)}">'
        scope_suffix = "&amp;" + escape(urlencode({"finding": finding_filter}), quote=True)
    params = {"scope": scope}
    if q: params["q"] = q
    if platform != "all": params["platform"] = platform
    if finding_filter != "all": params["finding"] = finding_filter
    def page_link(number: int) -> str:
        href = action + "?" + urlencode({**params, "page": number})
        return f'<a class="pg" href="{escape(href, quote=True)}">{number}</a>'
    if page_count == 1:
        pager = '<span class="pg" aria-current="page">1</span>'
    else:
        shown = {1, page_count, *range(max(1, page - 1), min(page_count, page + 1) + 1)}
        pager_bits, previous = [], 0
        for number in sorted(shown):
            if number > previous + 1:
                pager_bits.append('<span class="pg" aria-hidden="true">…</span>')
            pager_bits.append(
                f'<span class="pg" aria-current="page">{number}</span>'
                if number == page else page_link(number)
            )
            previous = number
        pager = ''.join(pager_bits)
    first_result = start + 1 if filtered else 0
    last_result = start + len(visible)
    result_label = ("evidence records used in findings" if scope == "used" else "screened conversations" if scope == "screened"
                    else "audience experiences" if all_label == "Audience experiences"
                    else "qualified experiences" if all_label == "Qualified experiences" else "analysed conversations")
    screened_note = ('<p style="margin:0 0 18px;font-size:14px;color:var(--muted)">Qualified experiences appear first, then other '
                     'records by stored relevance (primary, secondary, then low or off-topic). Records that did not qualify remain included.</p>'
                     if scope == "screened" else "")
    screened_tab = (f'<a role="tab" aria-selected="{"true" if scope == "screened" else "false"}" class="btn {"btn-primary" if scope == "screened" else "btn-secondary"}" '
                    f'href="{action}?scope=screened{scope_suffix}">All screened conversations · {len(screened_rows):,}</a>' if screened_available else "")
    # Screened and qualified totals stay separate: the depth target counts screened records.
    set_note = (f" {len(rows):,} qualified first-person experiences from {len(project.get('screened_evidence', [])):,} screened conversations."
                if project.get("screened_evidence") else "")
    return f'''{_project_header(project, 'evidence')}<div style="display:flex;align-items:flex-end;justify-content:space-between;gap:30px;flex-wrap:wrap;margin-bottom:24px"><div><div class="eyebrow">Evidence</div><h2>Evidence</h2><p class="lead" style="margin-top:6px">Verbatim text, stable Evidence IDs and canonical sources.{escape(set_note)}</p></div>{download}</div><div role="tablist" aria-label="Evidence view" style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:18px"><a role="tab" {scope_used} class="btn {'btn-primary' if scope == 'used' else 'btn-secondary'}" href="{action}?scope=used{scope_suffix}">Used in findings · {used_count}</a><a role="tab" aria-selected="{'true' if scope == 'all' else 'false'}" class="btn {'btn-primary' if scope == 'all' else 'btn-secondary'}" href="{action}?scope=all{scope_suffix}">{all_label} · {len(rows):,}</a>{screened_tab}</div>{screened_note}{finding_context}<div class="card"><form class="ev-toolbar" method="get" action="{action}"><input type="hidden" name="scope" value="{escape(scope)}"><input type="search" name="q" placeholder="Search this evidence" aria-label="Search evidence" value="{escape(q, quote=True)}"><select name="platform" aria-label="Filter by platform"><option value="all">Platform: All</option><option value="X" {'selected' if platform == 'X' else ''}>X</option><option value="YouTube" {'selected' if platform == 'YouTube' else ''}>YouTube</option></select>{finding_input}<button class="btn btn-secondary btn-sm" type="submit">Apply</button></form>{''.join(cards) if cards else '<div style="padding:44px 30px;text-align:center"><p>No evidence matches these filters</p></div>'}<div class="ev-foot"><span style="font-size:14px;color:var(--muted)">Results {first_result}–{last_result} of {len(filtered)} {result_label}</span><div class="pager">{pager}</div></div></div>'''


def _language_gap(project: Mapping[str, Any], csrf: str = "", query: Mapping[str, list[str]] | None = None,
                  submitted: Mapping[str, Any] | None = None, error: str = "") -> str:
    if project.get("execution_mode") == "LIVE_VALIDATION" or project.get("saved_live_output_replay"):
        return _live_language_gap(project, csrf, query, submitted, error)
    input_state = (query or {}).get("state", [""])[-1] == "input" or not project.get("outputs", {}).get("LANGUAGE_GAP")
    head = _project_header(project, "messaging-gap") + '<span class="sr">What companies often say</span>'
    if input_state:
        message = "Build wealth and accelerate your journey to financial freedom."
        return head + f'''<div class="gap-input-shell"><div class="eyebrow">Messaging Gap</div><h2>Find the gap in your brand messaging</h2><p class="lead gap-input-lead">Add the brand messages you use today. We’ll compare each with this research’s findings.</p><form class="card pad gap-input-card" method="post" action="/research/{project['id']}/generate-messaging-gap" data-gap-form><input type="hidden" name="csrf_token" value="{escape(csrf)}"><div class="form-2col gap-input-grid"><div class="form-main"><div class="field" style="margin-bottom:0"><span class="flabel">Your brand messages</span><div data-gap-messages><div class="bm-card" data-gap-card><div class="bm-head"><span class="bm-n" data-gap-number>Brand message 1</span><button type="button" class="bm-remove" data-gap-remove hidden>Remove</button></div><label class="bm-label" for="g-msg-1" data-gap-message-label>Paste your brand message</label><textarea id="g-msg-1" name="message" data-gap-message data-gap-max="{BRAND_MESSAGE_MAX_CHARS}">{escape(message)}</textarea><div class="help"><span>One brand message per box · {BRAND_MESSAGE_MAX_CHARS} characters max</span><span data-gap-count>{len(message)} / {BRAND_MESSAGE_MAX_CHARS}</span></div><label class="bm-label" for="g-where-1" data-gap-where-label style="margin-top:8px">Where is it used? (optional)</label><input id="g-where-1" name="where" value="Homepage headline" data-gap-where></div></div><button type="button" class="btn btn-secondary btn-sm" style="width:100%" data-gap-add>Add another brand message</button></div></div><div class="form-side gap-input-side"><div class="field"><label for="g-site">Company website</label><input id="g-site" name="website" value="demofinancial.example"><div class="help">Stored as context. We do not crawl it.</div></div><div class="field"><label for="g-response">What should people do next? <span style="font-weight:400;color:var(--muted)">(optional)</span></label><input id="g-response" name="response" value="Start a monthly plan"></div><div class="estimate" data-gap-estimate>Estimated usage: <strong>8 credits</strong> for 1 message</div><button class="btn btn-primary" style="width:100%" data-gap-submit>Generate Messaging Gap · 8 credits</button></div></div></form></div>'''
    output_rows = list(project.get("outputs", {}).get("LANGUAGE_GAP", []))
    custom = next(
        (row for row in reversed(output_rows) if row.get("content", {}).get("messages")), None,
    )
    if custom:
        content = custom["content"]
        messages = list(content["messages"])
        analyses = list(content.get("analyses", []))
        version = int(content.get("version", custom.get("ordinal", 1)))
    else:
        messages = [
            {"text": "Build wealth and accelerate your journey to financial freedom.", "where": "Homepage headline"},
            {"text": "Invest 20% of your salary every month.", "where": "Paid social"},
        ]
        analyses = APPROVED["gap_analysis"]
        version = 1
    cards = []
    for index, message in enumerate(messages):
        analysis = analyses[index % len(analyses)]
        box = lambda label, value, tint=False: f'<div class="gap-box{" tint" if tint else ""}"><div class="gap-bk">{label}</div><p>{escape(value)}</p></div>'
        cards.append(f'''<div class="gap-card"><div class="gap-head"><span class="gap-cc-n">Brand message {index+1}</span><span></span><span class="gap-cc-sign" aria-hidden="true">−</span></div><div class="gap-grid">{box('What you say', message['text'])}{box('What the audience says', analysis['audience'])}{box('The gap', analysis['gap'])}{box('Why it matters', analysis['why'])}{box('The opportunity', analysis['opportunity'])}{box('Suggested rewrite', analysis['rewrite'], True)}</div><div class="gap-foot"><span>{escape(analysis['support'])}</span><a class="btn-sm" href="/research/{project['id']}/evidence">View evidence ↗</a></div></div>''')
    message_count = len(messages)
    credits = message_count * 8
    noun = "message" if message_count == 1 else "messages"
    return head + f'''<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:24px;flex-wrap:wrap;margin-bottom:10px"><div><div class="eyebrow">Messaging Gap</div><h2>Your messaging gaps</h2></div><a class="btn btn-primary btn-sm" href="/research/{project['id']}/messaging-gap?state=input">Generate new version · 8 credits</a></div><div style="font-size:13px;color:var(--muted);margin-bottom:20px">Version {version} · 2 September 2026 · {message_count} {noun} compared against 10 findings · {credits} credits used</div><div class="card" style="overflow:hidden;max-width:960px;margin-bottom:20px"><div style="padding:22px 26px;background:var(--ink)"><div style="font-size:11px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;color:#7FB8AF;margin-bottom:9px">Overall alignment</div><p style="margin:0 0 14px;font-size:clamp(18px,2vw,22px);line-height:1.35;font-weight:600;color:#fff">Your messaging is compared with the 10 recurring experiences found in this research.</p><div style="display:flex;gap:8px;flex-wrap:wrap"><span class="chip" style="color:#DCE7EA;background:rgba(255,255,255,.09);border:0">{message_count} {noun} reviewed</span><span class="chip" style="color:#DCE7EA;background:rgba(255,255,255,.09);border:0">10 findings considered</span></div></div></div>{''.join(cards)}<p class="lead" style="margin-top:4px;font-size:13px;max-width:820px">A framing difference, not a performance claim. Nothing here says one phrase will outperform another without testing.</p>'''


def _hooks(project: Mapping[str, Any], csrf: str = "", query: Mapping[str, list[str]] | None = None) -> str:
    if project.get("execution_mode") == "LIVE_VALIDATION" or project.get("saved_live_output_replay"):
        return _live_hooks(project, csrf, query)
    query = query or {}
    output_rows = list(project.get("outputs", {}).get("HOOK", []))
    custom = next(
        (row for row in reversed(output_rows) if row.get("content", {}).get("hooks")), None,
    )
    persisted_source = (
        f'{int(custom["content"].get("source_finding_ordinal", 1)):02d}' if custom else "01"
    )
    persisted_count = str(int(custom["content"].get("count", 5))) if custom else "5"
    finding = query.get("finding", [persisted_source])[-1]
    if finding not in {f"{value:02d}" for value in range(1, 11)}:
        finding = persisted_source
    count_value = query.get("count", [persisted_count])[-1]
    count = 5 if count_value == "5" else 10
    input_state = query.get("state", [""])[-1] == "input" or not output_rows
    head = _project_header(project, "hooks") + '<span class="sr">Generate Hooks</span>'
    if input_state:
        options = "".join(f'<option value="{i:02d}" {"selected" if f"{i:02d}" == finding else ""}>Finding {i:02d} · {escape(APPROVED["findings"][i-1]["t"].rstrip("."))}</option>' for i in range(1, 11))
        credits = 6 if count == 5 else 12
        return head + f'''<div style="max-width:780px"><div class="eyebrow">Hooks</div>
<h2>Generate hooks from your research</h2>
<p class="lead" style="margin:8px 0 20px;max-width:620px">Choose one finding. We’ll turn it into five or ten audience-grounded hooks.</p>
<form class="card pad" method="post" action="/research/{project['id']}/generate-hooks">
<input type="hidden" name="csrf_token" value="{escape(csrf)}">
<div class="field"><label for="h-source">Source finding</label><select id="h-source" name="source">{options}</select></div>
<div class="field"><span class="flabel">Number of hooks</span>
<input type="hidden" name="count" value="{count}" data-hook-count-input>
<div class="hook-count" role="radiogroup" aria-label="Number of hooks">
<button type="button" value="5" class="hook-count-option" role="radio" aria-checked="{'true' if count == 5 else 'false'}" tabindex="{0 if count == 5 else -1}" data-hook-set="count" data-hook-val="5" data-hook-count-option="5">5</button>
<button type="button" value="10" class="hook-count-option" role="radio" aria-checked="{'true' if count == 10 else 'false'}" tabindex="{0 if count == 10 else -1}" data-hook-set="count" data-hook-val="10" data-hook-count-option="10">10</button>
</div></div>
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:0 16px">
<div class="field"><label for="h-include">What to include <span style="font-weight:400;color:var(--muted)">(optional)</span></label><input id="h-include" name="include" placeholder="A theme, product or phrase to lean on"></div>
<div class="field"><label for="h-avoid">What to avoid <span style="font-weight:400;color:var(--muted)">(optional)</span></label><input id="h-avoid" name="avoid" placeholder="For example: no guaranteed returns"></div></div>
<div class="estimate" data-hook-estimate>Estimated usage: <strong>{credits} credits</strong> for {count} hooks</div>
<button class="btn btn-primary" data-hook-submit style="width:100%">Generate {count} Hooks · {credits} credits</button></form></div>'''
    if custom:
        content = custom["content"]
        hooks = list(content["hooks"])
        source_ordinal = int(content["source_finding_ordinal"])
        source_title = str(content["source_finding_title"])
        hook_count = int(content["count"])
        credits = int(content["credits"])
        version = int(content.get("version", 1))
    else:
        source_ordinal = 1
        source_title = str(APPROVED["findings"][0]["t"]).rstrip(".")
        hook_count = 10
        credits = 12
        version = 1
        hooks = [
            {"n": f"Hook {index:02d}", "t": item["t"], "why": item["why"], "src": "Finding 01"}
            for index, item in enumerate(APPROVED["hook_sets"]["01"][:hook_count], 1)
        ]
    cards = []
    source_label = f"Finding {source_ordinal:02d}"
    for index, item in enumerate(hooks, 1):
        cards.append(f'''<div class="hook" data-copy-group="hooks" data-source-finding="{source_ordinal:02d}"><div class="hook-top"><div class="hook-top-row"><span class="hook-n">Hook {index:02d}</span><button class="btn-sm hook-copy" type="button" data-copy-text="{escape(str(item['t']), quote=True)}">Copy</button></div><p class="hook-t" data-copy-value>{escape(str(item['t']))}</p></div><div class="hook-body"><div style="font-size:10px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--teal);margin-bottom:6px">Why this hook</div><div class="hook-why-row"><p class="hook-why">{escape(str(item['why']))}</p><a class="btn-sm hook-ev" href="/research/{project['id']}/evidence?finding={source_label.replace(' ', '+')}">View evidence ↗</a></div></div></div>''')
    regenerate = urlencode({"state": "input", "finding": f"{source_ordinal:02d}", "count": str(hook_count)})
    return head + f'''<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:24px;flex-wrap:wrap;margin-bottom:10px"><div><div class="eyebrow">Hooks</div><h2>{hook_count} hooks</h2></div><div style="display:flex;gap:8px"><button class="btn btn-secondary btn-sm" type="button" data-copy-all="hooks">Copy all</button><a class="btn btn-primary btn-sm" href="/research/{project['id']}/hooks?{regenerate}">Generate new version · {credits} credits</a></div></div><div style="font-size:13px;color:var(--muted);margin-bottom:22px" data-hook-source-meta>Version {version} · Source: {source_label} · {escape(source_title)} · 2 September 2026 · {credits} credits used</div><div style="max-width:820px">{''.join(cards)}</div>'''


def _marketing_brief(project: Mapping[str, Any], csrf: str = "", query: Mapping[str, list[str]] | None = None) -> str:
    if project.get("execution_mode") == "LIVE_VALIDATION" or project.get("saved_live_output_replay"):
        return _live_marketing_brief(project, csrf, query)
    input_state = (query or {}).get("state", [""])[-1] == "input" or not project.get("outputs", {}).get("MARKETING_BRIEF")
    head = _project_header(project, "marketing-brief") + '<span class="sr">Suggested next actions</span>'
    if input_state:
        return head + f'''<div class="brief-input-shell"><div class="eyebrow">Marketing Brief</div><h2>Build your marketing brief</h2><p class="lead brief-input-lead">Turn your research into a focused, evidence-backed plan for what to say, who to reach and what to do next.</p><form class="card brief-input-card" method="post" action="/research/{project['id']}/generate-marketing-brief"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><div class="form-2col brief-input-grid"><div class="form-main"><div class="brief-included"><div class="brief-included-k">Included automatically</div><div>Research findings and evidence</div></div><label class="brief-gap-choice"><input type="checkbox" name="use_gap" checked><span><strong>Include Messaging Gap</strong><span>Adds your completed messaging analysis.</span></span></label><div class="field"><label for="b-purpose">What is this brief for?</label><textarea id="b-purpose" name="purpose" maxlength="300">Q4 acquisition campaign for the flexible monthly plan.</textarea><div class="help">Written by you. We do not guess it.</div></div></div><div class="form-side"><div class="field"><label for="b-audience">Who will use this brief?</label><textarea id="b-audience" name="audience" maxlength="300">Salaried, 25–40, urban India</textarea><div class="help">Your words. Role, life stage and market all help.</div></div><div class="field"><label for="b-metrics">Success metrics</label><textarea id="b-metrics" name="metrics" maxlength="300" placeholder="For example: 400 qualified plan starts per month at under 900 rupees cost per start"></textarea><div class="help">Reproduced exactly. Left blank, the brief says so.</div></div><div class="estimate">Estimated usage: <strong>12 credits</strong></div><button class="btn btn-primary" style="width:100%">Generate Marketing Brief · 12 credits</button></div></div></form></div>'''
    sections = []
    plain = ["Your Marketing Brief", "Q4 acquisition campaign for the flexible monthly plan.", ""]
    for item in APPROVED["brief"]:
        body = item["d"]
        if item["n"] == "02": body += " This brief is for: Q4 acquisition campaign for the flexible monthly plan."
        if item["n"] == "04": body = "Salaried, 25–40, urban India"
        sections.append(f'''<div class="bsec" id="b-{escape(item['id'])}"><span class="bsec-n">{escape(item['n'])}</span><div><h3 style="font-size:18px;margin-bottom:8px">{escape(item['t'])}</h3><p style="margin:0 0 10px;font-size:15px;line-height:1.6;color:var(--body)">{escape(body)}</p><div class="support">{escape(item['s'])}</div></div></div>''')
        plain.extend([f"{item['n']}. {item['t']}", body, item["s"], ""])
    return head + f'''<div style="position:relative;display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap;margin-bottom:8px"><div><div class="eyebrow">Marketing Brief</div><h2>Your Marketing Brief</h2><p class="lead" style="margin:6px 0 0;font-size:15px">Q4 acquisition campaign for the flexible monthly plan.</p></div><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-secondary btn-sm" type="button" data-copy-target="brief-copy">Copy brief</button><button class="btn btn-secondary btn-sm" type="button" data-print-brief>Download PDF</button><a class="btn btn-primary btn-sm" href="/research/{project['id']}/marketing-brief?state=input">Generate new version · 12 credits</a></div></div><div style="font-size:13px;color:var(--muted);margin-bottom:8px">Version 1 · 2 September 2026 · source basis: 10 findings and Messaging Gap v1 · 12 credits used</div><div id="brief-copy" class="brief-print"><div class="print-head"><div class="print-mark">{_logo(29)}<span>Message Found</span></div><h1>Your Marketing Brief</h1><div style="font-size:11pt;line-height:1.4;color:#3F535C;margin:0 0 3mm">Q4 acquisition campaign for the flexible monthly plan.</div><div class="print-meta">Demo Financial Services Company · Financial freedom · India<br>Version 1 · 2 September 2026 · source basis: 10 findings and Messaging Gap v1</div></div><div class="print-ctx"><div><span class="pk">Topic</span><span class="pv">Financial freedom</span></div><div><span class="pk">Company</span><span class="pv">Demo Financial Services Company</span></div><div><span class="pk">Market</span><span class="pv">India</span></div><div><span class="pk">Analysed</span><span class="pv">1,000</span></div></div><div class="card" style="overflow:hidden;max-width:900px">{''.join(sections)}<div style="padding:22px 28px;background:var(--tint)" id="b-appendix"><div style="font-size:11px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;color:var(--teal);margin-bottom:10px">Evidence appendix</div><p style="margin:0 0 12px;font-size:14.5px;line-height:1.55">51 evidence records support this brief, each with its verbatim text, platform, date and canonical source.</p><a class="btn btn-secondary btn-sm" href="/research/{project['id']}/evidence">Open evidence appendix</a></div></div></div><p class="lead" style="margin-top:16px;font-size:13px;max-width:820px">A research-grounded working brief, not a finished strategy. Every recommendation traces to the findings and evidence named beneath it.</p>'''


from .downstream import BRAND_MESSAGE_MAX_CHARS  # noqa: E402


def _latest_live(project: Mapping[str, Any], output_type: str) -> Mapping[str, Any] | None:
    rows = list(project.get("downstream_outputs", {}).get(output_type, []))
    return rows[-1] if rows else None


#: Approved loading-card copy per downstream output (Messaging Gap 2026-09-14; Hooks and
#: Marketing Brief extended the same day). No timer, progress claim or stages.
GENERATION_CARDS = {
    "messaging-gap": ("Messaging Gap", "Reviewing your brand messages",
                      "Comparing your messaging with the audience findings. This may take a moment."),
    "hooks": ("hooks", "Creating your hooks",
              "Turning audience findings into hooks for your chosen format. This may take a moment."),
    "marketing-brief": ("marketing brief", "Preparing your marketing brief",
                        "Bringing your audience findings and campaign inputs together. This may take a moment."),
}


def _live_generation_state(project: Mapping[str, Any], active: str, label: str,
                           row: Mapping[str, Any], card: tuple[str, str] | None = None) -> str:
    try:
        started = datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    except (KeyError, ValueError):
        elapsed = 0
    endpoint = f'/api/research/{escape(str(project["id"]))}/downstream/{escape(str(row["id"]))}'
    if card is None and active in GENERATION_CARDS:
        label, *card = GENERATION_CARDS[active]
    if card:
        # Shared approved card: native .card, heading, lead text and teal dots.
        heading, support = card
        return _project_header(project, active) + (
            f'<div class="gen-wait" data-generation-state="generating" data-generation-card '
            f'data-generation-label="{escape(label)}" '
            f'data-generation-id="{escape(str(row["id"]))}" data-generation-endpoint="{endpoint}">'
            f'<div class="card gen-wait-card" role="status" aria-live="polite">'
            f'<span class="gen-dots" aria-hidden="true"><i></i><i></i><i></i></span>'
            f'<h2 data-generation-heading>{escape(heading)}</h2>'
            f'<p class="lead" data-generation-support>{escape(support)}</p>'
            f'<div class="gen-wait-action" data-generation-action hidden>'
            f'<a class="btn btn-secondary btn-sm" href="">Refresh page</a></div></div></div>'
        )
    message = "Still generating — this is taking a little longer than usual." if elapsed > 60 else f"Generating your {label}…"
    return _project_header(project, active) + (
        f'<div style="min-height:360px;display:grid;place-items:center" data-generation-state="generating" '
        f'data-generation-id="{escape(str(row["id"]))}" data-generation-endpoint="/api/research/{escape(str(project["id"]))}/downstream/{escape(str(row["id"]))}"><p role="status">{escape(message)}</p></div>'
    )


def _live_error(row: Mapping[str, Any] | None) -> str:
    if not row or row.get("status") != "FAILED":
        return ""
    return '<div class="notice notice-warn" role="alert"><strong>Generation stopped</strong><span>Your inputs are preserved. Retry when ready.</span></div>'


def _live_language_gap(project: Mapping[str, Any], csrf: str,
                       query: Mapping[str, list[str]] | None,
                       submitted: Mapping[str, Any] | None = None, error: str = "") -> str:
    latest = _latest_live(project, "LANGUAGE_GAP")
    if latest and latest["status"] == "GENERATING":
        return _live_generation_state(project, "messaging-gap", "Messaging Gap", latest)
    input_state = bool(submitted) or (query or {}).get("state", [""])[-1] == "input" or not latest or latest["status"] == "FAILED"
    head = _project_header(project, "messaging-gap")
    if input_state:
        # A refused submission is shown again exactly as it was typed, beside the message that explains the refusal.
        prior = submitted or (latest or {}).get("inputs") or {"messages":[{"text":"","where":""}],"website":"","response":""}
        if not prior.get("messages"):
            prior = {**prior, "messages": [{"text": "", "where": ""}]}
        cards = []
        for index, item in enumerate(prior["messages"], 1):
            cards.append(f'''<div class="bm-card" data-gap-card><div class="bm-head"><span class="bm-n" data-gap-number>Brand message {index}</span><button type="button" class="bm-remove" data-gap-remove {'hidden' if len(prior['messages']) == 1 else ''}>Remove</button></div><label class="bm-label" for="g-msg-{index}" data-gap-message-label>Paste your brand message</label><textarea id="g-msg-{index}" name="message" data-gap-message data-gap-max="{BRAND_MESSAGE_MAX_CHARS}"{' aria-invalid="true"' if len(str(item['text'])) > BRAND_MESSAGE_MAX_CHARS else ''}>{escape(str(item['text']))}</textarea><div class="help"><span>One brand message per box · {BRAND_MESSAGE_MAX_CHARS} characters max · 5 messages maximum</span><span data-gap-count{' style="color:var(--err)"' if len(str(item['text'])) > BRAND_MESSAGE_MAX_CHARS else ''}>{len(str(item['text']))} / {BRAND_MESSAGE_MAX_CHARS}</span></div><label class="bm-label" for="g-where-{index}" data-gap-where-label>Where is it used? (optional)</label><input id="g-where-{index}" name="where" maxlength="80" value="{escape(str(item.get('where','')), quote=True)}" data-gap-where></div>''')
        version = int(latest["version"]) + 1 if latest else 1
        # A brand-message refusal is shown under the messages; anything else (the website) beside the website field.
        message_error = error if error.startswith("Brand message") or "brand message" in error else ""
        site_error = "" if message_error else error
        # The saved demo replays results produced before website reading existed.
        site_help = ("Stored as context. We do not crawl it." if project.get("saved_demo")
                     else "We read the headlines and main text on this one page.")
        return head + _live_error(latest) + f'''<div class="gap-input-shell"><div class="eyebrow">Messaging Gap</div><h2>Find the gap in your brand messaging</h2><p class="lead gap-input-lead">Add the brand messages you use today. We’ll compare each with this research’s findings.</p><form class="card pad gap-input-card" method="post" action="/research/{project['id']}/generate-messaging-gap" data-gap-form data-downstream-generate><input type="hidden" name="csrf_token" value="{escape(csrf)}"><input type="hidden" name="generation_version" value="{version}"><div class="form-2col gap-input-grid"><div class="form-main"><div class="field"><span class="flabel">Your brand messages</span><div data-gap-messages>{''.join(cards)}</div><div class="help" data-gap-length-error role="alert" style="color:var(--err)"{'' if message_error else ' hidden'}>{escape(message_error)}</div><button type="button" class="btn btn-secondary btn-sm" style="width:100%" data-gap-add>Add another brand message</button></div></div><div class="form-side gap-input-side"><div class="field"><label for="g-site">Company website</label><input id="g-site" name="website" inputmode="url" autocomplete="url" spellcheck="false" value="{escape(str(prior.get('website','')), quote=True)}"{' aria-describedby="g-site-error" aria-invalid="true"' if site_error else ''}><div class="help">{site_help}</div>{f'<div class="help" id="g-site-error" role="alert" style="color:var(--err)">{escape(site_error)}</div>' if site_error else ''}</div><div class="field"><label for="g-response">What should people do next? <span>(optional)</span></label><input id="g-response" name="response" maxlength="200" value="{escape(str(prior.get('response','')), quote=True)}"></div><div class="estimate" data-gap-estimate></div><button class="btn btn-primary" data-gap-submit style="width:100%">Generate Messaging Gap</button></div></div></form></div>'''
    output = latest["output"]
    counts = output["overall_alignment"]
    considered = sum(int(counts[key]) for key in ("aligned", "framed_differently", "not_addressed"))
    messages = {
        int(item.get("message_index", index)): input_row
        for index, (item, input_row) in enumerate(zip(
            output["cards"], (latest.get("inputs") or {}).get("messages", []),
        ), 1)
    }
    cards = []
    for index, card in enumerate(output["cards"], 1):
        fields = (
            ("What you say", card["what_you_say"], False),
            ("What the audience says", card["audience_says"], False),
            ("The gap", card["gap"], False),
            ("Why it matters", card["why_it_matters"], False),
            ("The opportunity", card["opportunity"], False),
            ("Suggested rewrite", card["suggested_rewrite"], True),
        )
        boxes = ''.join(
            f'<div class="gap-box{" tint" if tint else ""}"><div class="gap-bk">{escape(label)}</div>'
            f'<p>{escape(str(value))}</p></div>'
            for label, value, tint in fields
        )
        message = messages.get(int(card.get("message_index", index)), {})
        classifications = card.get("finding_classifications", [])
        aligned = sum(str(row.get("classification")) == "Aligned" for row in classifications)
        framed = sum(str(row.get("classification")) == "Framed differently" for row in classifications)
        where = str(message.get("where", "")).strip() or "Placement not supplied"
        summary = f"{aligned} aligned · {framed} framed differently"
        generation_ordinals = _finding_ordinals(project, latest)
        card_ordinals = list(dict.fromkeys(
            generation_ordinals[str(finding_id)]
            for finding_id in card.get("finding_ids", [])
            if str(finding_id) in generation_ordinals
        ))
        finding_links = ", ".join(
            f'<a href="{_finding_href(str(project["id"]), ordinal)}">{ordinal:02d}</a>'
            for ordinal in card_ordinals
        )
        support_action = (
            f'<span class="gap-finding-links">View supporting '
            f'{"finding" if len(card_ordinals) == 1 else "findings"}: {finding_links}</span>'
            if card_ordinals else ""
        )
        cards.append(
            f'<div class="gap-card"><div class="gap-head"><span class="gap-cc-n">Brand message {index}</span>'
            f'<span class="gap-cc-where">{escape(where)}</span><span class="gap-cc-sum">{escape(summary)}</span>'
            f'</div><div class="gap-grid">{boxes}</div><div class="gap-foot gap-foot-action">'
            f'{support_action}</div></div>'
        )
    credits = len(output["cards"]) * 8
    when = _display_date(str(latest.get("completed_at", "")))
    date_meta = f" · {escape(when)}" if when else ""
    website = (latest.get("evidence_pack") or {}).get("website_messaging")
    if website and website.get("status") == "CHECKED":
        page = urlparse(str(website.get("final_url") or website.get("requested_url") or ""))
        date_meta += f" · Website page checked: {escape(page.netloc + (page.path if page.path not in ('', '/') else ''))}"
    elif website and website.get("identity_conflict"):
        date_meta += " · Website not used: different site from this research’s company website"
    elif website:
        date_meta += " · Website not checked successfully"
    return head + f'''<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:24px;flex-wrap:wrap;margin-bottom:10px"><div><div class="eyebrow">Messaging Gap</div><h2>Your messaging gaps</h2></div><a class="btn btn-primary btn-sm" href="/research/{project['id']}/messaging-gap?state=input">Generate new version · {credits} credits</a></div><div style="font-size:13px;color:var(--muted);margin-bottom:20px">Version {latest['version']}{date_meta} · {len(output['cards'])} brand messages compared against {considered} findings · {credits} credits used</div><div class="card gap-alignment"><div class="gap-k">Overall alignment</div><p>{escape(str(output['project_summary']))}</p><div class="gap-alignment-counts"><span>{int(counts['aligned'])} aligned</span><span>{int(counts['framed_differently'])} framed differently</span><span>{int(counts['not_addressed'])} not addressed</span></div></div>{''.join(cards)}'''


def _live_hooks(project: Mapping[str, Any], csrf: str,
                query: Mapping[str, list[str]] | None) -> str:
    latest = _latest_live(project, "HOOK")
    if latest and latest["status"] == "GENERATING":
        return _live_generation_state(project, "hooks", "hooks", latest)
    input_state = (query or {}).get("state", [""])[-1] == "input" or not latest or latest["status"] == "FAILED"
    head = _project_header(project, "hooks")
    if input_state:
        prior = (latest or {}).get("inputs") or {"source":1,"count":5,"include":"","avoid":""}
        options = ''.join(f'<option value="{int(row["ordinal"])}" {"selected" if int(row["ordinal"])==int(prior["source"]) else ""}>Finding {int(row["ordinal"]):02d} · {escape(str(row["title"]))}</option>' for row in [f for f in project["findings"] if active_support.eligible(f)][:10])
        count, version = int(prior["count"]), int(latest["version"]) + 1 if latest else 1
        credits = 6 if count == 5 else 12
        return head + _live_error(latest) + f'''<div style="max-width:780px"><div class="eyebrow">Hooks</div><h2>Generate hooks from your research</h2><p class="lead">Choose one finding. We’ll turn it into five or ten audience-grounded hooks.</p><form class="card pad" method="post" action="/research/{project['id']}/generate-hooks" data-downstream-generate><input type="hidden" name="csrf_token" value="{escape(csrf)}"><input type="hidden" name="generation_version" value="{version}"><div class="field"><label for="h-source">Source finding</label><select id="h-source" name="source">{options}</select></div><div class="field"><span class="flabel">Number of hooks</span><input type="hidden" name="count" value="{count}" data-hook-count-input><div class="hook-count" role="radiogroup" aria-label="Number of hooks"><button type="button" value="5" class="hook-count-option" role="radio" aria-checked="{'true' if count==5 else 'false'}" data-hook-count-option="5">5</button><button type="button" value="10" class="hook-count-option" role="radio" aria-checked="{'true' if count==10 else 'false'}" data-hook-count-option="10">10</button></div></div><div class="field"><label for="h-include">What to include (optional)</label><input id="h-include" name="include" maxlength="150" value="{escape(str(prior.get('include','')), quote=True)}"><div class="help">E.g. a phrase or call to action</div></div><div class="field"><label for="h-avoid">What to avoid (optional)</label><input id="h-avoid" name="avoid" maxlength="150" value="{escape(str(prior.get('avoid','')), quote=True)}"></div><div class="estimate" data-hook-estimate>Estimated usage: <strong>{credits} credits</strong> for {count} hooks</div><button class="btn btn-primary" data-hook-submit>Generate {count} Hooks · {credits} credits</button></form></div>'''
    hooks = latest["output"]["hooks"]
    ordinal_map = _finding_ordinals(project, latest)
    first_finding_id = str(hooks[0].get("finding_id", "")) if hooks else ""
    source_ordinal = ordinal_map.get(first_finding_id, int((latest.get("inputs") or {}).get("source", 1)))
    source_finding = next(
        (row for row in project.get("findings", []) if int(row.get("ordinal", 0)) == source_ordinal),
        {},
    )
    cards = []
    for index, row in enumerate(hooks, 1):
        ordinal = ordinal_map.get(str(row.get("finding_id", "")))
        finding_link = (
            f'<a class="btn-sm hook-ev" href="{_finding_href(str(project["id"]), ordinal)}">View finding ↗</a>'
            if ordinal is not None else ""
        )
        cards.append(f'''<div class="hook" data-copy-group="hooks"><div class="hook-top"><div class="hook-top-row"><span class="hook-n">Hook {index:02d}</span><button class="btn-sm hook-copy" type="button" data-copy-text="{escape(str(row['text']), quote=True)}">Copy</button></div><p class="hook-t" data-copy-value>{escape(str(row['text']))}</p></div><div class="hook-body"><div class="hook-why-label">Why this hook</div><div class="hook-why-row"><p class="hook-why">{escape(str(row['why']))}</p>{finding_link}</div></div></div>''')
    count = len(hooks); credits = 6 if count == 5 else 12
    when = _display_date(str(latest.get("completed_at", "")))
    date_meta = f" · {escape(when)}" if when else ""
    source_title = str(source_finding.get("title", "")).rstrip(".")
    return head + f'''<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:24px;flex-wrap:wrap;margin-bottom:10px"><div><div class="eyebrow">Hooks</div><h2>{count} hooks</h2></div><div style="display:flex;gap:8px"><button class="btn btn-secondary btn-sm" type="button" data-copy-all="hooks">Copy all</button><a class="btn btn-primary btn-sm" href="/research/{project['id']}/hooks?state=input">Generate new version · {credits} credits</a></div></div><div style="font-size:13px;color:var(--muted);margin-bottom:22px" data-hook-source-meta>Version {latest['version']} · Source: Finding {source_ordinal:02d}{' · ' + escape(source_title) if source_title else ''}{date_meta} · {count} hooks · {credits} credits used</div><div style="max-width:820px">{''.join(cards)}</div>'''


def _live_marketing_brief(project: Mapping[str, Any], csrf: str,
                          query: Mapping[str, list[str]] | None) -> str:
    latest = _latest_live(project, "MARKETING_BRIEF")
    if latest and latest["status"] == "GENERATING":
        return _live_generation_state(project, "marketing-brief", "Marketing Brief", latest)
    input_state = (query or {}).get("state", [""])[-1] == "input" or not latest or latest["status"] == "FAILED"
    head = _project_header(project, "marketing-brief")
    if input_state:
        prior = (latest or {}).get("inputs") or {"purpose":"","audience":"","metrics":"","use_gap":True}
        version = int(latest["version"]) + 1 if latest else 1
        return head + _live_error(latest) + f'''<div class="brief-input-shell"><div class="eyebrow">Marketing Brief</div><h2>Build your marketing brief</h2><p class="lead brief-input-lead">Turn your research into a focused, evidence-backed plan for what to say, who to reach and what to do next.</p><form class="card brief-input-card" method="post" action="/research/{project['id']}/generate-marketing-brief" data-downstream-generate><input type="hidden" name="csrf_token" value="{escape(csrf)}"><input type="hidden" name="generation_version" value="{version}"><div class="form-2col brief-input-grid"><div class="form-main"><div class="brief-included"><div class="brief-included-k">Included automatically</div><div>Research findings and evidence</div></div><label class="brief-gap-choice"><input type="checkbox" name="use_gap" {'checked' if prior.get('use_gap') else ''}><span><strong>Include Messaging Gap</strong><span>Adds your latest completed messaging analysis.</span></span></label><div class="field"><label for="b-purpose">What is this brief for?</label><textarea id="b-purpose" name="purpose" maxlength="300" required>{escape(str(prior.get('purpose','')))}</textarea></div></div><div class="form-side"><div class="field"><label for="b-audience">Who will use this brief?</label><textarea id="b-audience" name="audience" maxlength="300" required>{escape(str(prior.get('audience','')))}</textarea></div><div class="field"><label for="b-metrics">Success metrics</label><textarea id="b-metrics" name="metrics" maxlength="300">{escape(str(prior.get('metrics','')))}</textarea><div class="help">Reproduced exactly. Left blank, the brief says so.</div></div><div class="estimate">Estimated usage: <strong>12 credits</strong></div><button class="btn btn-primary">Generate Marketing Brief · 12 credits</button></div></div></form></div>'''
    output = latest["output"]
    inputs = latest.get("inputs") or {}
    purpose = str(inputs.get("purpose", "")).strip()
    audience = str(inputs.get("audience", ""))
    metrics = str(inputs.get("metrics", ""))
    sections = []
    # Brief contract v2 (2026-09-14) writes its own audience and measurement sections; v1 outputs
    # and the saved demo keep the rendering they were produced for.
    # v3 (2026-09-15) has no verbatim section and returns next actions as separate `items`.
    v2 = (latest.get("evidence_pack") or {}).get("brief_contract") in {"marketing-brief-v2-2026-09-14", "marketing-brief-v3-2026-09-15"}
    for row in output["sections"]:
        title = str(row["title"])
        body = str(row["body"])
        if v2:
            pass
        elif title.casefold() == "audience definition" and audience:
            body = audience
        elif title.casefold() == "success metrics":
            body = metrics if metrics.strip() else (
                "Not supplied. Add your own measures in the setup and they will appear here "
                "exactly as written. We never invent a target."
            )
        if title.casefold() == "what people say, verbatim":
            body_html = '<div class="brief-quotes">' + ''.join(
                f'<blockquote>{escape(quote.strip())}</blockquote>'
                for quote in body.split("\n\n") if quote.strip()
            ) + '</div>'
        else:
            body_html = f'<p class="brief-body">{escape(body)}</p>' if body.strip() or not row.get("items") else ""
        if row.get("items"):
            body_html += '<ol class="brief-actions">' + ''.join(
                f'<li>{escape(str(item))}</li>' for item in row["items"]) + '</ol>'
        support = _support_references(
            project, list(row["finding_ids"]), list(row["evidence_ids"]), latest,
        )
        sections.append(
            f'<div class="bsec" id="b-{int(row["number"]):02d}"><span class="bsec-n">{int(row["number"]):02d}</span>'
            f'<div><h3>{escape(title)}</h3>{body_html}{support}</div></div>'
        )
    when = _display_date(str(latest.get("completed_at", "")))
    succeeded_gaps = [
        row for row in project.get("downstream_outputs", {}).get("LANGUAGE_GAP", [])
        if row.get("status") == "SUCCEEDED"
    ]
    gap_basis = f" and Messaging Gap v{int(succeeded_gaps[-1]['version'])}" if inputs.get("use_gap") and succeeded_gaps else ""
    source_basis = f"{len(project.get('findings', []))} findings{gap_basis}"
    date_meta = f" · {escape(when)}" if when else ""
    purpose_line = purpose or "Purpose not supplied"
    return head + f'''<div style="position:relative;display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap;margin-bottom:8px"><div><div class="eyebrow">Marketing Brief</div><h2>Your Marketing Brief</h2><p class="lead brief-purpose">{escape(purpose_line)}</p></div><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-secondary btn-sm" type="button" data-copy-target="brief-copy">Copy brief</button><button class="btn btn-secondary btn-sm" type="button" data-print-brief>Download PDF</button><a class="btn btn-primary btn-sm" href="/research/{project['id']}/marketing-brief?state=input">Generate new version · 12 credits</a></div></div><div class="brief-version">Version {latest['version']}{date_meta} · source basis: {escape(source_basis)} · 12 credits used</div><div id="brief-copy" class="brief-print"><section class="print-cover"><div class="print-mark">{(STATIC_ROOT / 'message-found' / 'message-found-lockup-light.svg').read_text(encoding='utf-8')}</div><div class="print-cover-rule"></div><div class="print-cover-kicker">Marketing Brief</div><h1>Your Marketing Brief</h1><p class="print-cover-purpose">{escape(purpose_line)}</p><p class="print-cover-context">{escape(str(project['company_name']))} · {escape(str(project['topic']))}{(' · ' + escape(_shown_market(project['target_market']))) if _shown_market(project['target_market']) else ''}</p><p class="print-cover-version">Version {latest['version']}{date_meta} · source basis: {escape(source_basis)}</p></section><div class="card brief-sections">{''.join(sections)}</div></div><p class="lead" style="margin-top:16px;font-size:13px;max-width:820px">A research-grounded working brief, not a finished strategy. Every recommendation traces to the findings named beneath it.</p>'''


def _account_page(
    user: Mapping[str, Any], workspace: Mapping[str, Any], csrf: str,
    *, section: str = "profile", preview: Mapping[str, Any] | None = None,
) -> str:
    del preview
    tabs = f'''<div class="ptabs" role="tablist" aria-label="Account sections"><a class="ptab" role="tab" aria-selected="{'true' if section == 'profile' else 'false'}" href="/account">Profile &amp; workspace</a><a class="ptab" role="tab" aria-selected="{'true' if section == 'usage' else 'false'}" href="/account/usage">Usage</a></div>'''
    if section == "profile":
        name = str(user.get("display_name", "")); initials = "".join(x[:1] for x in name.split()[:2]).upper() or "QA"
        content = f'''<div class="eyebrow">Account</div><h1>Profile &amp; workspace</h1>{tabs}<div style="max-width:780px"><div class="card pad" style="margin-bottom:20px"><h3 style="margin:0 0 18px;font-size:17px">Your profile</h3><div style="display:flex;gap:20px;align-items:flex-start;flex-wrap:wrap;margin-bottom:24px"><div style="flex:none;width:76px;height:76px;border-radius:50%;background:var(--ink);color:#fff;display:flex;align-items:center;justify-content:center;font-size:27px;font-weight:600">{escape(initials)}</div><div style="min-width:200px;flex:1"><div style="font-size:16px;font-weight:600;margin-bottom:4px">Profile image</div><p style="margin:0 0 12px;font-size:14px;line-height:1.55;color:var(--muted)">Your initials are shown until you upload an image. Square images work best.</p><div style="display:flex;gap:8px"><button type="button" class="btn btn-secondary btn-sm">Upload image</button><button type="button" class="btn-sm">Remove</button></div></div></div><div class="field"><label for="a-name">Full name</label><input id="a-name" value="{escape(name, quote=True)}"></div><div class="field"><label for="a-email">Email address</label><input id="a-email" value="{escape(str(user.get('email','')), quote=True)}"><div style="margin-top:9px;display:flex;align-items:center;gap:9px"><span class="chip" style="color:var(--teal);background:#F0F6F5;border-color:#BFD9D4">Verified</span><span style="font-size:13.5px;color:var(--muted)">Changing your email sends a confirmation link to the new address.</span></div></div></div><div class="card pad" style="margin-bottom:20px"><h3 style="margin:0 0 18px;font-size:17px">Workspace</h3><div class="field"><label for="a-ws">Workspace name</label><input id="a-ws" value="{escape(str(workspace.get('name', user.get('workspace_name',''))), quote=True)}"></div><div class="field"><label for="a-company">Default company context</label><input id="a-company" value="Demo Financial Services Company"><div class="help">Prefills New Research and is reused by the Marketing Brief, so you do not enter it each time.</div></div></div><div class="card" style="overflow:hidden;margin-bottom:20px"><div style="padding:22px 26px;display:flex;justify-content:space-between;gap:20px"><div><h3 style="font-size:17px">Subscription</h3><p class="lead">Private beta access. Credits are included while the beta runs.</p></div><span class="chip">Private beta</span></div><div style="padding:18px 26px;background:#FBFCFC;border-top:1px solid var(--line)"><a class="btn btn-secondary btn-sm" href="/account/usage">View usage</a></div></div><div style="display:flex;gap:10px;flex-wrap:wrap"><button type="button" class="btn btn-primary">Save changes</button><button type="button" class="btn btn-secondary">Discard</button></div></div>'''
    else:
        series = APPROVED["usage_series"]["weekly"]
        peak = max(x["v"] for x in series)
        bars = "".join(f'''<div style="flex:1;min-width:0;display:flex;flex-direction:column;align-items:center;gap:9px;height:100%;justify-content:flex-end"><span style="font-size:12px;font-weight:600">{x['v']}</span><div style="width:100%;height:{max(3,round(x['v']/peak*100))}%;background:{'var(--ink)' if x['v']==peak else '#C6D9D5'};border-radius:5px 5px 0 0" role="img" aria-label="{escape(x['l'])}: {x['v']} credits"></div><span style="font-size:12px;color:var(--muted);white-space:nowrap">{escape(x['l'])}</span></div>''' for x in series)
        transactions = (("2 Sep 2026", "Marketing Brief · Financial freedom", "−12"), ("2 Sep 2026", "Messaging Gap · Financial freedom · 2 messages", "−16"), ("1 Sep 2026", "Hooks · Financial freedom", "−6"), ("1 Sep 2026", "Audience Research · Everyday saving habits", "−74"), ("28 Aug 2026", "Audience Research · cancelled, unused credits returned", "+22"))
        rows = "".join(f'<div class="urow"><span style="font-size:14px;color:var(--muted)">{d}</span><span style="font-size:15px">{escape(w)}</span><span class="amt">{a}</span></div>' for d,w,a in transactions)
        usage_json = escape(json.dumps(APPROVED["usage_series"], separators=(",", ":")), quote=True)
        controls = ''.join(
            f'<button type="button" class="usage-range-option" data-range="{key}" data-usage-range="{key}" '
            f'aria-pressed="{"true" if key == "weekly" else "false"}">{key.title()}</button>'
            for key in ("daily", "weekly", "monthly")
        )
        content = f'''<div class="eyebrow">Account</div><h1>Usage</h1>{tabs}<div style="max-width:900px"><div class="usage-cards"><div class="ucard ink"><div class="k">Credits remaining</div><div class="v">280</div><div class="u-unit">&nbsp;</div></div><div class="ucard"><div class="k">Used this month</div><div class="v">102</div><div class="u-unit">credits</div></div><div class="ucard"><div class="k">Busiest day</div><div class="v v-date">2 September</div><div class="u-unit">40 credits used</div></div></div><div style="margin-bottom:22px"><button type="button" class="btn btn-primary btn-sm" data-add-credits>Add credits</button></div><div class="card" style="overflow:hidden;margin-bottom:20px" data-usage-chart data-usage-series="{usage_json}"><div style="padding:18px 26px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between"><h3 style="font-size:16px">Credits used</h3><div class="usage-range" role="group" aria-label="Usage range">{controls}</div></div><div style="padding:26px"><div style="display:flex;align-items:flex-end;gap:14px;height:180px" data-usage-bars>{bars}</div></div></div><div class="card" style="overflow:hidden"><div style="padding:16px 26px;border-bottom:1px solid var(--line);font-size:11px;font-weight:700;letter-spacing:.13em;text-transform:uppercase;color:var(--muted)">Transaction history</div>{rows}</div></div>{_credits_modal()}'''
    if section == "usage":
        content = '<span class="sr">Conversations analysed</span>' + content
    return _layout("Account", content, csrf=csrf, active="account")


def _credits_modal() -> str:
    return '''<div class="ac-scrim" data-credit-scrim hidden></div><div class="ac-wrap" data-credit-modal hidden><div class="ac-modal" role="dialog" aria-modal="true" aria-labelledby="ac-title"><div class="ac-head"><h2 id="ac-title">Add credits</h2><button type="button" class="ac-x" data-credit-close aria-label="Close">✕</button></div><div class="ac-note"><span class="ac-note-k">US$1 = 10 credits</span><span class="ac-note-v">Credits are used by research runs and by generating a Messaging Gap, Hooks or a Marketing Brief.</span></div><div class="ac-field"><label for="credit-amount">Amount to add</label><div class="ac-input"><span class="ac-cur">$</span><input id="credit-amount" type="text" inputmode="decimal" value="10" aria-describedby="credit-help"></div><div class="ac-row"><span class="ac-help" id="credit-help">Enter an amount between $5 and $90</span><span class="ac-credits" data-credit-total>100 credits</span></div></div><div class="ac-field"><label for="credit-method">Payment method</label><select id="credit-method"><option>Visa ending in 1995</option><option>+ Add payment method</option></select></div><div class="ac-foot"><button type="button" class="btn btn-secondary btn-sm" data-credit-close>Cancel</button><button type="button" class="btn btn-primary btn-sm" data-credit-continue>Continue</button></div><div class="ac-help" style="margin-top:12px">No payment provider is connected, so Continue does not complete a purchase or change your balance.</div></div></div>'''


def _evidence_rows(project: Mapping[str, Any], scope: str) -> list[dict[str, Any]]:
    """Rows of one Evidence scope: used ⊆ all (qualified) ⊆ screened (screened-depth projects only)."""
    if scope == "screened":
        return _screened_evidence(project)
    rows = _approved_evidence(project)
    return [row for row in rows if row.get("finding")] if scope == "used" else rows


def _evidence_csv(project: Mapping[str, Any], scope: str) -> str:
    rows = _evidence_rows(project, scope)
    stream = io.StringIO()
    screened = scope == "screened"
    writer = csv.DictWriter(stream, fieldnames=(("export_scope", "evidence_id", "verbatim_text", "platform", "date", "qualification_status", "screening_labels", "linked_finding", "source_url")
                                                if screened else ("evidence_id", "verbatim_text", "platform", "date", "linked_finding", "evidence_basis", "source_url")))
    writer.writeheader()
    for row in rows:
        basis = {
            "DIRECT": "Direct audience statement",
            "CONTEXT_SUPPORTED": "Audience statement supported by source context",
            "SOURCE_TOPIC_MARKET_CONTEXT": "Topic and market confirmed by the source context",
            "DEFENSIBLE_INDIA_TEXT_OR_CONTEXT": "India confirmed by the text or source context",
        }.get(str(row.get("basis", "")), str(row.get("basis", "")).replace("_", " ").title())
        if screened:
            writer.writerow({"export_scope": "All screened conversations", "evidence_id": row["id"], "verbatim_text": row["text"], "platform": row["platform"],
                             "date": _display_date(str(row["date"])), "qualification_status": row["eligibility"], "screening_labels": row["labels"],
                             "linked_finding": row.get("finding") or "", "source_url": row["source_url"]})
            continue
        writer.writerow({"evidence_id": row["id"], "verbatim_text": row["text"], "platform": row["platform"], "date": _display_date(str(row["date"])), "linked_finding": row.get("finding") or "", "evidence_basis": basis, "source_url": row["source_url"]})
    return stream.getvalue()


def _evidence_export_rows(project: Mapping[str, Any], scope: str) -> list[dict[str, str]]:
    rows = _evidence_rows(project, scope)
    exported = []
    for row in rows:
        basis = {
            "DIRECT": "Direct audience statement",
            "CONTEXT_SUPPORTED": "Audience statement supported by source context",
            "SOURCE_TOPIC_MARKET_CONTEXT": "Topic and market confirmed by the source context",
            "DEFENSIBLE_INDIA_TEXT_OR_CONTEXT": "India confirmed by the text or source context",
        }.get(str(row.get("basis", "")), str(row.get("basis", "")).replace("_", " ").title())
        exported.append({
            "evidence_id": str(row["id"]),
            "verbatim_text": str(row["text"]),
            "platform": str(row["platform"]),
            "date": _display_date(str(row["date"])),
            "date_source": str(row["date"]),
            "linked_finding": str(row.get("finding") or ""),
            "evidence_basis": basis,
            "source_url": str(row["source_url"]),
            **({"qualification_status": str(row["eligibility"]), "screening_labels": str(row["labels"])} if scope == "screened" else {}),
        })
    return exported


def _evidence_xlsx(project: Mapping[str, Any], scope: str) -> bytes:
    """Build a styled, text-safe XLSX evidence export with no external dependency."""
    rows = _evidence_export_rows(project, scope)
    columns = ((
        ("evidence_id", "Evidence ID", 27),
        ("verbatim_text", "Verbatim text", 82),
        ("platform", "Platform", 14),
        ("date", "Date", 16),
        ("qualification_status", "Qualification status", 30),
        ("screening_labels", "Stored screening labels", 60),
        ("linked_finding", "Linked finding", 22),
        ("source_url", "Source URL", 58),
    ) if scope == "screened" else (
        ("evidence_id", "Evidence ID", 27),
        ("verbatim_text", "Verbatim text", 82),
        ("platform", "Platform", 14),
        ("date", "Date", 16),
        ("linked_finding", "Linked finding", 22),
        ("evidence_basis", "Evidence basis", 42),
        ("source_url", "Source URL", 58),
    ))

    def text_cell(ref: str, value: str, style: int = 2) -> str:
        return (
            f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">'
            f'{xml_escape(value)}</t></is></c>'
        )

    sheet_rows = []
    header = "".join(
        text_cell(f"{chr(65 + index)}1", label, 1)
        for index, (_, label, _) in enumerate(columns)
    )
    sheet_rows.append(f'<row r="1" ht="26" customHeight="1">{header}</row>')
    hyperlinks, rels = [], []
    epoch = date(1899, 12, 30)
    for row_index, row in enumerate(rows, 2):
        cells = []
        for column_index, (key, _, _) in enumerate(columns):
            ref = f"{chr(65 + column_index)}{row_index}"
            if key == "date":
                try:
                    parsed = datetime.fromisoformat(row["date_source"].replace("Z", "+00:00")).date()
                except ValueError:
                    cells.append(text_cell(ref, row[key]))
                else:
                    cells.append(f'<c r="{ref}" s="3"><v>{(parsed - epoch).days}</v></c>')
            elif key == "source_url":
                cells.append(text_cell(ref, row[key], 4))
                if _safe_url(row[key]) != "#":
                    relationship_id = f"rId{len(rels) + 1}"
                    hyperlinks.append(f'<hyperlink ref="{ref}" r:id="{relationship_id}"/>')
                    rels.append(
                        f'<Relationship Id="{relationship_id}" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                        f'Target={quoteattr(row[key])} TargetMode="External"/>'
                    )
            else:
                cells.append(text_cell(ref, row[key]))
        sheet_rows.append(
            f'<row r="{row_index}" ht="72" customHeight="1">{"".join(cells)}</row>'
        )
    final_row = max(1, len(rows) + 1)
    widths = "".join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, (_, _, width) in enumerate(columns, 1)
    )
    hyperlink_xml = f'<hyperlinks>{"".join(hyperlinks)}</hyperlinks>' if hyperlinks else ""
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<dimension ref="A1:G{final_row}"/><sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews><sheetFormatPr defaultRowHeight="15"/>'
        f'<cols>{widths}</cols><sheetData>{"".join(sheet_rows)}</sheetData>'
        f'<autoFilter ref="A1:G{final_row}"/>{hyperlink_xml}'
        '<pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>'
        '</worksheet>'
    )
    relationships = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(rels)}</Relationships>'
    )
    styles = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="d mmm yyyy"/></numFmts>
<fonts count="3"><font><sz val="11"/><name val="Aptos"/><family val="2"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Aptos Display"/></font><font><u/><color rgb="FF1F5F5B"/><sz val="11"/><name val="Aptos"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF0B1F2A"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border/><border><left/><right/><top/><bottom style="thin"><color rgb="FFDCE4E7"/></bottom><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="5"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf><xf numFmtId="49" fontId="0" fillId="0" borderId="1" xfId="0" quotePrefix="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf><xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="top"/></xf><xf numFmtId="49" fontId="2" fillId="0" borderId="1" xfId="0" quotePrefix="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
<dxfs count="0"/><tableStyles count="0" defaultTableStyle="TableStyleMedium2" defaultPivotStyle="PivotStyleLight16"/>
</styleSheet>'''
    workbook = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="SHEET_NAME" sheetId="1" r:id="rId1"/></sheets><calcPr calcId="191029" fullCalcOnLoad="1" forceFullCalc="1"/></workbook>'''.replace(
        "SHEET_NAME", "All screened conversations" if scope == "screened" else "Evidence")
    workbook_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'''
    content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>'''
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        archive.writestr("xl/worksheets/_rels/sheet1.xml.rels", relationships)
    return stream.getvalue()


def _internal_fixture_page(csrf: str, error: str = "") -> str:
    alert = f'<p class="err">{escape(error)}</p>' if error else ""
    body = f'''<section class="card pad" style="max-width:720px;margin:8vh auto"><div class="eyebrow">Internal tool</div><h1>Fixture replay</h1>{alert}<form method="post" action="/internal/fixture-replay"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><input type="hidden" name="company_name" value="Demo Financial Services Company"><input type="hidden" name="topic" value="Financial Freedom"><input type="hidden" name="target_market" value="India"><div class="field"><label>Fixture depth<select name="depth"><option value="100">100</option><option value="1000">1,000</option></select></label></div><button class="btn btn-primary">Start fixture replay</button></form></section>'''
    return _layout("Internal fixture replay", body, csrf=csrf)


def _message_page(message: str) -> str:
    return _layout("Message Found", f'<section class="card pad" style="max-width:560px;margin:8vh auto"><h1>{escape(message)}</h1><a class="btn btn-primary" href="/">Back home</a></section>', nav=False)


def _target_completion_eta(project: Mapping[str, Any]) -> int | None:
    # Also suppress stale historical extrapolations on reload and polling. No
    # validated budget/source-feasibility forecast exists for live research yet.
    if project.get("execution_mode") == "LIVE_VALIDATION":
        return None
    return project.get("eta_seconds")


def _progress_activity(project: Mapping[str, Any]) -> tuple[bool, bool]:
    """(show the cycling dots, screened target reached while work continues) for the existing progress notice."""
    state_kind = _progress_state(project)[0]
    if project.get("execution_mode") != "LIVE_VALIDATION":
        return (not _settled(project) and state_kind not in OPERATIONAL_KINDS), False
    running = str(project.get("status", "")) in {"RUNNING", "QUEUED", "SYNTHESIZING"} and state_kind == "running"
    analyzed, requested = int(project.get("conversations_analyzed", 0) or 0), int(project.get("requested_depth", 0) or 0)
    reached = running and (str(project.get("status")) == "SYNTHESIZING" or (requested > 0 and analyzed >= requested))
    return running, reached


def _progress_payload(detail: Mapping[str, Any]) -> Mapping[str, Any]:
    depth, analyzed = int(detail["requested_depth"]), int(detail["conversations_analyzed"])
    stage = _display_stage(detail)
    state_kind, status_message = _progress_state(detail)
    settled = _settled(detail)
    return {
        "status": detail["status"], "state_kind": state_kind,
        "status_message": status_message, "stage": stage,
        "stage_label": STAGES[stage],
        "now_message": (
            "Finishing the current safe batch"
            if state_kind == "stopping" else PROGRESS_NOW[stage]
        ),
        "analyzed": min(depth, max(0, analyzed)), "depth": depth,
        "useful": int(detail["useful_experiences"]),
        "percent": round(min(100, 100 * analyzed / depth), 1),
        "eta_seconds": _target_completion_eta(detail) if settled else None,
        # The client must not fill the bar or show an estimate before the first
        # confirmed admission: nothing measurable exists yet. `settled` also tells
        # the client to stop the illustration — on a refresh after the first
        # admission it opens settled rather than replaying the introduction.
        "settled": settled,
        "operational": state_kind in OPERATIONAL_KINDS,
        "dots": _progress_activity(detail)[0],
        "target_reached": _progress_activity(detail)[1],
        "reached": sorted(_reached_stages(detail)),
        "terminal": detail["status"] not in {
            "QUEUED", "RUNNING", "SYNTHESIZING", "CANCEL_REQUESTED",
        },
    }


def _is_approved(project: Mapping[str, Any]) -> bool:
    try:
        interpretation = json.loads(str(project.get("interpretation_json", "{}")))
    except json.JSONDecodeError:
        interpretation = {}
    return (
        project.get("execution_mode") == "DEMO"
        and interpretation.get("fixture_version") == APPROVED["fixture_version"]
    )


def _approved_evidence(project: Mapping[str, Any]) -> list[dict[str, Any]]:
    if _is_approved(project):
        return [{**row, "findings": [row["finding"]] if row.get("finding") else [], "source_url": f"https://example.invalid/{row['id']}"} for row in APPROVED["evidence"]]
    finding_by_id: dict[str, set[int]] = {}
    for finding in project.get("findings", []):
        for link in finding.get("evidence", []):
            finding_by_id.setdefault(str(link["evidence_id"]), set()).add(int(finding['ordinal']))
    rows = []
    combined = {row["evidence_id"]: row for row in project.get("evidence", [])}
    combined.update({row["evidence_id"]: row for row in project.get("screened_evidence", [])})
    for row in combined.values():
        labels = [f"Finding {ordinal:02d}" for ordinal in sorted(finding_by_id.get(str(row["evidence_id"]), set()))]
        qualified = row.get("qualified")
        eligibility = ("Qualified audience experience" if qualified else "Not qualified as supporting evidence") if qualified is not None else ""
        dimensions = row.get("qualification") or {}
        basis = eligibility + (". " + str(dimensions.get("market_reason", "")) if dimensions else "")
        if qualified is False:
            # Screened but not qualified (2026-09-15): kept in the database and ledger, never shown or exported as
            # a conversation. "Qualified experiences" is the qualified set; "Used in findings" its linked subset.
            continue
        rows.append({"id": row["evidence_id"], "platform": _platform_label(str(row["platform"])), "date": row.get("source_timestamp", ""), "finding": "; ".join(labels) or None, "findings": labels, "text": row["verbatim_text"], "basis": basis or row.get("evidence_basis", row.get("market_reason", "")), "eligibility": eligibility, "source_url": row["source_url"]})
    return rows


#: All screened conversations ordering (2026-09-15), from stored labels only: 0 qualified; 1 relevance PRIMARY; 2 relevance
#: SECONDARY on a matching or uncertain topic; 3 relevance LOW, topic EXCLUDED (off-topic) or labels missing.
def _screened_tier(row: Mapping[str, Any]) -> int:
    if row.get("qualified"):
        return 0
    relevance = str(row.get("classification") or "")
    topic = str((row.get("qualification") or {}).get("topic_match") or "")
    if relevance == "PRIMARY" and topic != "EXCLUDED":
        return 1
    if relevance == "SECONDARY" and topic != "EXCLUDED":
        return 2
    return 3


def _screened_evidence(project: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every screened record of a screened-depth project, qualified or not, with its stored qualification status and the
    stored screening labels exactly as saved (relevance class and qualification dimensions). No explanation is derived.
    Ordered by `_screened_tier`, then evidence ID (stable), before any filtering or pagination.
    Display and export only: finding links and downstream packs never read this set."""
    finding_by_id: dict[str, set[int]] = {}
    for finding in project.get("findings", []):
        for link in finding.get("evidence", []):
            finding_by_id.setdefault(str(link["evidence_id"]), set()).add(int(finding["ordinal"]))
    rows = []
    for row in sorted(project.get("screened_evidence", []), key=lambda r: (_screened_tier(r), str(r["evidence_id"]))):
        qualified = bool(row.get("qualified"))
        labels = [f"relevance {row['classification']}"] if row.get("classification") else []
        for key, value in (row.get("qualification") or {}).items():
            if key.endswith("_quote"):
                if str(value).strip():
                    labels.append(f'{key.replace("_", " ")} "{value}"')
            elif key != "market_reason":
                labels.append(f"{key.replace('_', ' ')} {value}")
        findings = [f"Finding {ordinal:02d}" for ordinal in sorted(finding_by_id.get(str(row["evidence_id"]), set()))] if qualified else []
        eligibility = "Qualified audience experience" if qualified else "Not qualified as supporting evidence"
        rows.append({"id": row["evidence_id"], "platform": _platform_label(str(row["platform"])), "date": row.get("source_timestamp", ""),
                     "finding": "; ".join(findings) or None, "findings": findings, "text": row["verbatim_text"], "qualified": qualified,
                     "eligibility": eligibility, "labels": "; ".join(labels),
                     "basis": eligibility + (". Stored screening labels: " + "; ".join(labels) if labels else ""),
                     "source_url": row["source_url"]})
    return rows


def _safe_url(value: str) -> str:
    return value if value.startswith(("https://", "http://")) else "#"


def _platform_label(value: str) -> str:
    return "YouTube" if value.upper() == "YOUTUBE" else value.title() if value.upper() != "X" else "X"


def _date_label(value: str) -> str:
    if not value: return ""
    year, month, day = value[:10].split("-")
    months = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{int(day)} {months[int(month)]} {year}"
