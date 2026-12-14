"""Shared HTML fragments for parser tests."""

from __future__ import annotations


def widget(msg_id: int, when: str, text: str, views: str = "12") -> str:
    return (
        '<div class="tgme_widget_message_wrap">'
        f'<div data-post="oi_detector/{msg_id}">'
        f'<div class="tgme_widget_message_text">{text}</div>'
        '<div class="tgme_widget_message_footer">'
        f'<span class="tgme_widget_message_views">{views}</span>'
        f'<time datetime="{when}"></time>'
        "</div></div></div>"
    )


GREEN = (
    "🔥🔥🔥 🟢 #1000PEPE $0.00001234 • ⭐️ 10/10 • OI [15m] • 🔈3<br/>"
    "🟩+16.86%   🟩+0.24% (15m)<br/>"
    "RSI 58.79 (15m) • 55.84 (1h) • 43.2 (4h) • 36.92 (24h)<br/>"
    "Long/Short 0.82 (5m) • 0.75 (15m) • 0.95 (1h) • 1.06 (24h)<br/>"
    "Volume +24.15% (24h) Funding 0.3106%<br/>"
    "1000PEPEUSDT.P"
)

RED = "🔴 #LISTA $0.10158 • ⭐️ 9/10 • OI [15m] • 🔈4<br/>Funding -0.0072%<br/>LISTAUSDT.P"
