"""Ask FallGuard: answer questions about the event database, in Vietnamese or English.

How it works (deliberately *not* free-form SQL generation):

1. the question is folded (lower-case, accents removed) and mapped to an **intent** plus parameters
   (time range, risk level, camera, event id);
2. the intent runs fixed, parameterised read queries through :class:`fallguard.db.SqlStore` and the
   shared analytics in :mod:`fallguard.analysis.insights`;
3. the numbers are phrased from templates, with cards, links to the exact events and optional chart data.

Because nothing the user types is ever interpolated into SQL, the chatbot cannot modify or leak
anything beyond what these read functions return. It is a rules-based planner, not a language model:
phrasings it does not recognise get a help message with example questions.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fallguard.analysis import insights
from fallguard.db.store import SqlStore

MAX_MESSAGE_CHARS = 500
EVENT_ID = re.compile(r"\bFALL-\d+-[0-9A-F]+\b", re.IGNORECASE)
CAMERA_ID = re.compile(r"\bCAM-[A-Z0-9][A-Z0-9-]*\b", re.IGNORECASE)
VIETNAMESE_LETTERS = set("ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ")


def fold(text: str) -> str:
    """Lower-case and strip accents so 'Hôm nay' and 'hom nay' match the same rule."""

    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def has_any(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text for word in words)


@dataclass(slots=True)
class TimeRange:
    since: datetime | None
    until: datetime | None
    label: dict[str, str]  # noun form: "the last 24 hours"
    phrase: dict[str, str] = field(default_factory=lambda: {"en": "", "vi": ""})  # "in the last 24 hours"


@dataclass(slots=True)
class ChatReply:
    text: str
    intent: str
    language: str
    events: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)
    chart: dict[str, Any] | None = None
    suggestions: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    context_event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "intent": self.intent,
            "language": self.language,
            "events": self.events,
            "links": self.links,
            "chart": self.chart,
            "suggestions": self.suggestions,
            "data": self.data,
            "context_event_id": self.context_event_id,
        }


# --------------------------------------------------------------------------- phrases

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "none_found": "I found no {adj}events{tail}.",
        "found": "I found **{total}** {adj}{noun}{tail}{shown}.",
        "shown": " (showing the {n} most relevant)",
        "unack_none": "Every confirmed fall has been handled. Nothing is waiting for an acknowledgement.",
        "unack": "**{n}** confirmed fall{plural} {verb} not been acknowledged. The oldest has waited {oldest}.",
        "why_head": "**{id}** was raised because the evidence added up to a risk score of **{score}/100** ({band}).",
        "why_no_reasons": "This event was stored before reasons were recorded. What I can see: state {state}, "
                          "risk level {level}, fall probability {prob}.",
        "why_extra": "Fall probability peaked at {peak}; posture {posture}; activity {activity}; "
                     "lying for {lying}; inactive for {inactive}.",
        "why_evidence": "Verification notes: {items}.",
        "move_yes": "**Yes, the person was moving.** In the {win} before the fall began they moved on average "
                    "**{mean}** per step (above the {active} 'active' line), in {frac}% of the samples.",
        "move_light": "**Only lightly.** In the {win} before the fall began average movement was **{mean}** per "
                      "step ({frac}% of samples above the {still} stillness line).",
        "move_still": "**No, the person was almost still.** In the {win} before the fall began average movement "
                      "was **{mean}** per step, below the {still} stillness line.",
        "move_activity": "The recognised activity was mostly **{activity}**.",
        "move_none": "I cannot tell: no movement telemetry was recorded for {id} ({reason}).",
        "move_reason_no_telemetry": "it predates telemetry or came from a source without pose data",
        "move_reason_few": "too few pose samples in the {win} before the fall",
        "summary_head": "**Summary of {range}:** {total} event{plural}.",
        "summary_quiet": "**Summary of {range}:** no events were recorded. All quiet.",
        "summary_high": "{n} high-risk",
        "summary_unack": "{n} still unacknowledged",
        "summary_false": "{n} marked false alarm",
        "summary_true": "{n} confirmed true falls",
        "summary_resp": "Average response time {avg} (median {med}).",
        "summary_busy": "Busiest {bucket}: {label} with {count} event{plural}.",
        "summary_calls": "Video calls: {calls}.",
        "count": "There {verb} **{total}** {adj}{noun}{tail}.",
        "detail": "**{id}**: {state}, risk {level} ({score}/100), camera {camera}, at {time}. {ack}",
        "ack_yes": "Acknowledged by {by} ({status}).",
        "ack_no": "Not acknowledged yet.",
        "calls_none": "No video calls were placed {range}.",
        "calls": "Video calls {range}: {summary}.",
        "help": "I answer questions about the events stored in the database. Try one of these:",
        "unknown": "I did not understand that. I answer questions about events, risk, acknowledgements, "
                   "movement before a fall and summaries. Try one of these:",
        "need_event": "Tell me which event you mean (paste its id, or open it first) and ask again.",
        "event_missing": "I cannot find event {id}.",
        "used_latest": "(I used the most recent event, {id}.)",
        "no_events": "There are no events in the database yet.",
        "open": "Open {id}", "analytics": "Open the charts", "all_events": "All events",
        "risk_high": "high-risk", "risk_medium": "medium-risk", "risk_low": "low-risk",
        "f_unack": "unacknowledged", "f_false": "false-alarm",
        "f_camera": "from {camera}",
        "unit_s": "s", "unit_m": "min", "unit_h": "h", "bucket_hour": "hour", "bucket_day": "day",
        "calls_join": ", ",
        "q_today": "Show me all high-risk events today.",
        "q_why": "Why was this alert triggered?",
        "q_move": "Was the person moving before the fall?",
        "q_unack": "Which event has not been acknowledged?",
        "q_sum": "Summarize the last 24 hours.",
    },
    "vi": {
        "none_found": "Tôi không tìm thấy sự kiện{adj}{tail} nào.",
        "found": "Tôi tìm thấy **{total}** sự kiện{adj}{tail}{shown}.",
        "shown": " (hiển thị {n} sự kiện phù hợp nhất)",
        "unack_none": "Mọi cú ngã đã xác nhận đều được xử lý. Không có sự kiện nào đang chờ xác nhận.",
        "unack": "Có **{n}** cú ngã đã xác nhận nhưng **chưa ai xử lý**. Sự kiện cũ nhất đã chờ {oldest}.",
        "why_head": "**{id}** được báo động vì các bằng chứng cộng lại thành điểm rủi ro **{score}/100** ({band}).",
        "why_no_reasons": "Sự kiện này được lưu trước khi hệ thống ghi lý do. Điều tôi thấy: trạng thái {state}, "
                          "mức rủi ro {level}, xác suất ngã {prob}.",
        "why_extra": "Xác suất ngã đạt đỉnh {peak}; tư thế {posture}; hoạt động {activity}; "
                     "nằm {lying}; bất động {inactive}.",
        "why_evidence": "Ghi chú xác minh: {items}.",
        "move_yes": "**Có, người đó đang di chuyển.** Trong {win} trước khi ngã bắt đầu, mức chuyển động trung bình "
                    "là **{mean}** mỗi bước (cao hơn ngưỡng 'hoạt động' {active}), ở {frac}% số mẫu.",
        "move_light": "**Chỉ di chuyển nhẹ.** Trong {win} trước khi ngã bắt đầu, chuyển động trung bình là "
                      "**{mean}** mỗi bước ({frac}% số mẫu vượt ngưỡng đứng yên {still}).",
        "move_still": "**Không, người đó gần như đứng yên.** Trong {win} trước khi ngã bắt đầu, chuyển động trung bình "
                      "là **{mean}** mỗi bước, thấp hơn ngưỡng đứng yên {still}.",
        "move_activity": "Hoạt động được nhận diện chủ yếu là **{activity}**.",
        "move_none": "Tôi chưa thể kết luận: không có dữ liệu chuyển động được ghi cho {id} ({reason}).",
        "move_reason_no_telemetry": "sự kiện có trước khi ghi telemetry hoặc nguồn không có dữ liệu khung xương",
        "move_reason_few": "quá ít mẫu khung xương trong {win} trước khi ngã",
        "summary_head": "**Tóm tắt {range}:** {total} sự kiện.",
        "summary_quiet": "**Tóm tắt {range}:** không có sự kiện nào. Mọi thứ yên ổn.",
        "summary_high": "{n} nguy cơ cao",
        "summary_unack": "{n} chưa xác nhận",
        "summary_false": "{n} bị đánh dấu cảnh báo giả",
        "summary_true": "{n} té ngã thật đã xác nhận",
        "summary_resp": "Thời gian phản hồi trung bình {avg} (trung vị {med}).",
        "summary_busy": "{bucket} nhiều sự kiện nhất: {label} với {count} sự kiện.",
        "summary_calls": "Cuộc gọi video: {calls}.",
        "count": "Có **{total}** sự kiện{adj}{tail}.",
        "detail": "**{id}**: {state}, rủi ro {level} ({score}/100), camera {camera}, lúc {time}. {ack}",
        "ack_yes": "Đã được {by} xác nhận ({status}).",
        "ack_no": "Chưa ai xác nhận.",
        "calls_none": "Không có cuộc gọi video nào {range}.",
        "calls": "Cuộc gọi video {range}: {summary}.",
        "help": "Tôi trả lời các câu hỏi về sự kiện được lưu trong cơ sở dữ liệu. Bạn thử một trong các câu sau:",
        "unknown": "Tôi chưa hiểu câu này. Tôi trả lời về sự kiện, mức rủi ro, xác nhận xử lý, "
                   "chuyển động trước khi ngã và tóm tắt. Bạn thử một trong các câu sau:",
        "need_event": "Hãy cho tôi biết sự kiện nào (dán mã sự kiện, hoặc mở sự kiện trước) rồi hỏi lại.",
        "event_missing": "Tôi không tìm thấy sự kiện {id}.",
        "used_latest": "(Tôi dùng sự kiện gần nhất, {id}.)",
        "no_events": "Cơ sở dữ liệu chưa có sự kiện nào.",
        "open": "Mở {id}", "analytics": "Mở biểu đồ", "all_events": "Tất cả sự kiện",
        "risk_high": "nguy cơ cao", "risk_medium": "nguy cơ trung bình", "risk_low": "nguy cơ thấp",
        "f_unack": "chưa được xác nhận", "f_false": "bị đánh dấu cảnh báo giả",
        "f_camera": "từ {camera}",
        "unit_s": " giây", "unit_m": " phút", "unit_h": " giờ", "bucket_hour": "Giờ", "bucket_day": "Ngày",
        "calls_join": ", ",
        "q_today": "Cho tôi xem tất cả sự kiện nguy cơ cao hôm nay.",
        "q_why": "Vì sao cảnh báo này được kích hoạt?",
        "q_move": "Người đó có di chuyển trước khi ngã không?",
        "q_unack": "Sự kiện nào chưa được xác nhận?",
        "q_sum": "Tóm tắt 24 giờ qua.",
    },
}
CALL_VI = {"ENDED": "đã kết thúc", "MISSED": "nhỡ", "DECLINED": "bị từ chối", "CANCELLED": "đã hủy",
           "FAILED": "gián đoạn", "ACTIVE": "đang gọi", "RINGING": "đang đổ chuông"}


# ----------------------------------------------------------------------------- engine


class ChatEngine:
    def __init__(
        self,
        store: SqlStore,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC).astimezone(),
    ) -> None:
        self.store = store
        self._now = now

    # -- entry point ---------------------------------------------------------------
    def answer(self, message: str, *, event_id: str | None = None) -> ChatReply:
        text = (message or "").strip()[:MAX_MESSAGE_CHARS]
        lang = "vi" if (set(text.lower()) & VIETNAMESE_LETTERS) or self._vietnamese_keywords(fold(text)) else "en"
        if not text:
            return self._help(lang, unknown=False)
        folded = fold(text)
        intent = self._intent(folded, text)
        handler = {
            "movement": self._movement, "why": self._why, "unacknowledged": self._unacknowledged,
            "summary": self._summary, "count": self._count, "list": self._list, "detail": self._detail,
            "calls": self._calls,
        }.get(intent)
        if handler is None:
            return self._help(lang, unknown=intent == "unknown")
        return handler(lang, folded, text, event_id)

    # -- intent detection -------------------------------------------------------------
    @staticmethod
    def _vietnamese_keywords(folded: str) -> bool:
        return has_any(folded, (" su kien", "canh bao", "hom nay", "hom qua", "tom tat", "chua xac nhan",
                                "vi sao", "tai sao", "nguy co", "gio qua", "ngay qua", "cho toi", "bao nhieu",
                                "di chuyen", "truoc khi nga", "cuoc goi", "liet ke"))

    @staticmethod
    def _intent(folded: str, original: str) -> str:
        has_event = bool(EVENT_ID.search(original))
        about_event = has_any(folded, ("alert", "event", "fall", "canh bao", "su kien", "nga", "this one", "cai nay"))
        if has_any(folded, ("move", "moving", "motion", "movement", "walk", "di chuyen", "chuyen dong", "van dong",
                            "dung yen", "dang di")) and has_any(folded, ("before", "truoc", "prior")):
            return "movement"
        if has_any(folded, ("why", "how come", "vi sao", "tai sao", "ly do", "explain", "giai thich",
                            "what triggered", "cause")):
            return "why"
        if (re.search(r"(not|n't|never|no one|nobody)\s+(\w+\s+)?(been\s+)?(acknowledg|handl|answer|respond|review|check)",
                      folded)
                or re.search(r"chua\s+(duoc\s+)?(ai\s+)?(xac nhan|xu ly|tra loi|kiem tra)", folded)
                or has_any(folded, ("unacknowledged", "unhandled", "pending", "waiting", "chua ai",
                                    "needs attention", "can xu ly"))):
            return "unacknowledged"
        if has_any(folded, ("summar", "overview", "recap", "report", "tom tat", "tong quan", "bao cao",
                            "tinh hinh", "how was", "what happened")):
            return "summary"
        if has_any(folded, ("call", "cuoc goi")) and not about_event:
            return "calls"
        if has_any(folded, ("how many", "bao nhieu", "so luong", "count", "dem ")):
            return "count"
        if has_any(folded, ("show", "list", "find", "which", "what", "display", "liet ke", "cho toi xem",
                            "hien thi", "tim", "nhung su kien", "all ")) and about_event:
            return "list"
        if has_event:
            return "detail"
        if about_event and has_any(folded, ("high", "medium", "low", "cao", "trung binh", "thap", "false", "gia",
                                            "today", "hom nay", "yesterday", "hom qua", "latest", "moi nhat")):
            return "list"
        if has_any(folded, ("help", "giup", "hello", "hi ", "xin chao", "chao", "what can you")):
            return "help"
        return "unknown"

    # -- parameter extraction ------------------------------------------------------------
    def _range(self, folded: str, default_hours: float | None = None) -> TimeRange:
        now = self._now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        def fixed(en: str, vi: str, since: datetime | None, until: datetime | None) -> TimeRange:
            return TimeRange(since, until, {"en": en, "vi": vi}, {"en": en, "vi": vi})

        def rolling(hours: float) -> TimeRange:
            hours = int(min(max(hours, 1), 24 * 365))
            days = hours // 24 if hours > 48 and hours % 24 == 0 else None
            en = f"the last {days} days" if days else f"the last {hours} hour{'s' if hours != 1 else ''}"
            vi = f"{days} ngày qua" if days else f"{hours} giờ qua"
            return TimeRange(now - timedelta(hours=hours), now, {"en": en, "vi": vi},
                             {"en": f"in {en}", "vi": f"trong {vi}"})

        if has_any(folded, ("yesterday", "hom qua")):
            return fixed("yesterday", "hôm qua", midnight - timedelta(days=1), midnight)
        if has_any(folded, ("last week", "tuan truoc", "tuan qua")):
            return fixed("last week", "tuần trước", midnight - timedelta(days=midnight.weekday() + 7),
                         midnight - timedelta(days=midnight.weekday()))
        if has_any(folded, ("this week", "tuan nay")):
            return fixed("this week", "tuần này", midnight - timedelta(days=midnight.weekday()), now)
        if has_any(folded, ("this month", "thang nay")):
            return fixed("this month", "tháng này", midnight.replace(day=1), now)
        if has_any(folded, ("today", "hom nay")):
            return fixed("today", "hôm nay", midnight, now)
        match = re.search(r"(\d+)\s*(hours?|hrs?|h\b|gio|days?|ngay|weeks?|tuan)", folded)
        recent = has_any(folded, ("last", "past", "qua", "truoc", "trong", "recent", "gan day"))
        if match and recent:
            amount, unit = int(match.group(1)), match.group(2)
            per_unit = 24 * 7 if unit.startswith(("week", "tuan")) else 24 if unit.startswith(("day", "ngay")) else 1
            return rolling(amount * per_unit)
        if has_any(folded, ("last hour", "1 gio qua", "mot gio qua")):
            return rolling(1)
        if has_any(folded, ("last day", "ngay qua", "24h")):
            return rolling(24)
        if default_hours is not None:
            return rolling(default_hours)
        return TimeRange(None, None, {"en": "all time", "vi": "toàn bộ thời gian"})
    @staticmethod
    def _risk(folded: str) -> str | None:
        if has_any(folded, ("high", "cao", "nghiem trong", "critical", "serious")):
            return "HIGH"
        if has_any(folded, ("medium", "trung binh", "moderate")):
            return "MEDIUM"
        if has_any(folded, ("low risk", "low-risk", "thap")):
            return "LOW"
        return None

    def _filters(self, folded: str, original: str, *, default_hours: float | None = None) -> dict[str, Any]:
        window = self._range(folded, default_hours)
        filters: dict[str, Any] = {}
        risk = self._risk(folded)
        if risk:
            filters["risk_level"] = risk
        if window.since is not None:
            filters["since"] = window.since
        if window.until is not None:
            filters["until"] = window.until
        camera = CAMERA_ID.search(original)
        if camera:
            filters["camera_id"] = camera.group(0).upper()
        if has_any(folded, ("false alarm", "false-alarm", "canh bao gia", "bao dong gia", "bao gia")):
            filters["verdict"] = "false_alarm"
        if re.search(r"(not|n't|never)\s+(\w+\s+)?(been\s+)?acknowledg|unacknowledged"
                     r"|chua\s+(duoc\s+)?(xac nhan|xu ly)", folded):
            filters["acknowledged"] = False
        self._window = window
        return filters

    def _describe(self, lang: str, filters: dict[str, Any], window: TimeRange) -> tuple[str, str]:
        """Return (adjectives, tail) so each language places them naturally."""

        words = TEXT[lang]
        adjectives: list[str] = []
        if "risk_level" in filters:
            adjectives.append(words["risk_" + filters["risk_level"].lower()])
        if filters.get("acknowledged") is False:
            adjectives.append(words["f_unack"])
        if filters.get("verdict") == "false_alarm":
            adjectives.append(words["f_false"])
        tail: list[str] = []
        if "camera_id" in filters:
            tail.append(words["f_camera"].format(camera=filters["camera_id"]))
        if window.since is not None and window.phrase[lang]:
            tail.append(window.phrase[lang])
        tail_text = (" " + " ".join(tail)) if tail else ""
        if lang == "en":
            return (" ".join(adjectives) + " " if adjectives else ""), tail_text
        return ((" " + " ".join(adjectives)) if adjectives else ""), tail_text
    def _card(self, event: dict[str, Any], lang: str) -> dict[str, Any]:
        created = datetime.fromisoformat(event["created_at"])
        ack = event.get("acknowledgement")
        return {
            "event_id": event["event_id"],
            "url": f"/event/{event['event_id']}",
            "created_at": event["created_at"],
            "time": created.astimezone().strftime("%d/%m %H:%M"),
            "risk_level": event["risk_level"],
            "risk_score": event.get("risk_score"),
            "state": event["state"],
            "camera_id": event.get("camera_id"),
            "acknowledged": bool(ack),
            "ack_status": ack["status"] if ack else None,
            "ack_by": ack["by"] if ack else None,
            "escalation_level": event.get("escalation_level", 0),
            "waiting": self._duration(lang, (self._now() - created.astimezone()).total_seconds())
            if not ack else None,
        }

    def _duration(self, lang: str, seconds: float) -> str:
        words = TEXT[lang]
        seconds = max(0, int(seconds))
        if seconds < 60:
            return f"{seconds}{words['unit_s']}"
        if seconds < 3600:
            return f"{seconds // 60}{words['unit_m']} {seconds % 60}{words['unit_s']}".replace(" 0" + words["unit_s"], "")
        return f"{seconds // 3600}{words['unit_h']} {(seconds % 3600) // 60}{words['unit_m']}"

    def _resolve_event(self, lang: str, original: str, context_event_id: str | None) -> tuple[dict[str, Any] | None, str]:
        """Return (event, note). A note explains a fallback to the latest event."""

        match = EVENT_ID.search(original)
        wanted = match.group(0).upper() if match else context_event_id
        if wanted:
            event = self.store.get_event(wanted)
            if event is None:
                return None, TEXT[lang]["event_missing"].format(id=wanted)
            return event, ""
        latest = self.store.query_events(limit=1, order="recent")
        if not latest:
            return None, TEXT[lang]["no_events"]
        return latest[0], TEXT[lang]["used_latest"].format(id=latest[0]["event_id"])

    def _suggestions(self, lang: str) -> list[str]:
        words = TEXT[lang]
        return [words["q_today"], words["q_unack"], words["q_why"], words["q_move"], words["q_sum"]]

    def _help(self, lang: str, *, unknown: bool) -> ChatReply:
        return ChatReply(
            text=TEXT[lang]["unknown" if unknown else "help"],
            intent="unknown" if unknown else "help",
            language=lang,
            suggestions=self._suggestions(lang),
        )

    # -- intents -------------------------------------------------------------------------
    def _list(self, lang: str, folded: str, original: str, _ctx: str | None) -> ChatReply:
        filters = self._filters(folded, original)
        window = self._window
        order = "risk" if has_any(folded, ("highest", "riskiest", "cao nhat")) else "recent"
        total = self.store.count_events(**filters)
        events = self.store.query_events(limit=10, order=order, **filters)
        adjectives, tail = self._describe(lang, filters, window)
        words = TEXT[lang]
        if not events:
            return ChatReply(words["none_found"].format(adj=adjectives, tail=tail), "list", lang,
                             suggestions=self._suggestions(lang), data={"total": 0, "filters": _public(filters)})
        shown = words["shown"].format(n=len(events)) if total > len(events) else ""
        cards = [self._card(event, lang) for event in events]
        lines = [f"- {c['time']} · {c['risk_level']} {self._score(c)} · {c['camera_id'] or '—'} · "
                 f"{self._ack_text(lang, c)}" for c in cards]
        text = words["found"].format(total=total, adj=adjectives, tail=tail, shown=shown,
                                     noun="event" if total == 1 else "events")
        return ChatReply(
            "\n".join([text, *lines]), "list", lang, events=cards,
            links=[{"label": words["open"].format(id=c["event_id"]), "url": c["url"]} for c in cards[:5]]
            + [{"label": words["analytics"], "url": "/analytics"}],
            chart=self._risk_chart(lang, cards),
            suggestions=self._suggestions(lang),
            data={"total": total, "filters": _public(filters)},
            context_event_id=cards[0]["event_id"] if len(cards) == 1 else None,
        )
    def _count(self, lang: str, folded: str, original: str, _ctx: str | None) -> ChatReply:
        filters = self._filters(folded, original)
        total = self.store.count_events(**filters)
        adjectives, tail = self._describe(lang, filters, self._window)
        text = TEXT[lang]["count"].format(verb="is" if total == 1 else "are", total=total, adj=adjectives,
                                          tail=tail, noun="event" if total == 1 else "events")
        return ChatReply(text, "count", lang, suggestions=self._suggestions(lang),
                         links=[{"label": TEXT[lang]["analytics"], "url": "/analytics"}],
                         data={"total": total, "filters": _public(filters)})
    def _unacknowledged(self, lang: str, folded: str, original: str, _ctx: str | None) -> ChatReply:
        filters = self._filters(folded, original)
        filters["acknowledged"] = False
        filters.setdefault("state", "CONFIRMED_FALL")
        events = self.store.query_events(order="oldest", **filters)
        words = TEXT[lang]
        if not events:
            return ChatReply(words["unack_none"], "unacknowledged", lang, suggestions=self._suggestions(lang),
                             data={"total": 0})
        cards = [self._card(event, lang) for event in events[:10]]
        lines = [f"- **{c['event_id']}** · {c['time']} · {c['risk_level']} {self._score(c)} · "
                 f"{c['camera_id'] or '—'} · {c['waiting']}" + (f" · ⏰ x{c['escalation_level']}" if c["escalation_level"] else "")
                 for c in cards]
        head = words["unack"].format(n=len(events), oldest=cards[0]["waiting"],
                                     plural="" if len(events) == 1 else "s",
                                     verb="has" if len(events) == 1 else "have")
        return ChatReply(
            "\n".join([head, *lines]), "unacknowledged", lang, events=cards,
            links=[{"label": words["open"].format(id=c["event_id"]), "url": c["url"]} for c in cards[:5]],
            suggestions=self._suggestions(lang), data={"total": len(events)},
            context_event_id=cards[0]["event_id"] if len(cards) == 1 else None,
        )

    def _detail(self, lang: str, folded: str, original: str, ctx: str | None) -> ChatReply:
        event, note = self._resolve_event(lang, original, ctx)
        words = TEXT[lang]
        if event is None:
            return ChatReply(note, "detail", lang, suggestions=self._suggestions(lang))
        card = self._card(event, lang)
        ack = (words["ack_yes"].format(by=card["ack_by"] or "—", status=card["ack_status"])
               if card["acknowledged"] else words["ack_no"])
        text = words["detail"].format(id=event["event_id"], state=event["state"], level=event["risk_level"],
                                      score=self._score(card, plain=True), camera=card["camera_id"] or "—",
                                      time=card["time"], ack=ack)
        return ChatReply(text, "detail", lang, events=[card],
                         links=[{"label": words["open"].format(id=event["event_id"]), "url": card["url"]}],
                         suggestions=self._suggestions(lang), context_event_id=event["event_id"],
                         data={"event_id": event["event_id"]})

    def _why(self, lang: str, folded: str, original: str, ctx: str | None) -> ChatReply:
        event, note = self._resolve_event(lang, original, ctx)
        words = TEXT[lang]
        if event is None:
            return ChatReply(note, "why", lang, suggestions=self._suggestions(lang))
        info = insights.explain_event(event)
        card = self._card(event, lang)
        lines: list[str] = []
        if info["explanation"]:
            head = words["why_head"].format(id=event["event_id"], score=round(info["risk_score"] or 0),
                                            band=info["risk_band"] or event["risk_level"])
            lines.append(head)
            lines.extend(f"- {item}" for item in info["explanation"][1:])
        else:
            lines.append(words["why_no_reasons"].format(
                state=event["state"], level=event["risk_level"],
                prob=f"{(info['fall_probability'] or 0):.0%}"))
        extra = words["why_extra"].format(
            peak=f"{(info['peak_probability'] or info['fall_probability'] or 0):.0%}",
            posture=info["posture"] or "—", activity=info["activity"] or "—",
            lying=self._duration(lang, info["lying_seconds"] or 0),
            inactive=self._duration(lang, info["inactive_seconds"] or 0))
        lines.append(extra)
        if info["evidence"]:
            lines.append(words["why_evidence"].format(items="; ".join(info["evidence"][:4])))
        if note:
            lines.append(note)
        chart = None
        if info["factors"]:
            chart = {"type": "bars", "title": "Risk factors (points)" if lang == "en" else "Các yếu tố rủi ro (điểm)",
                     "items": [{"label": f["key"], "value": f["points"], "tooltip": f["label"]}
                               for f in info["factors"]], "signed": True}
        return ChatReply("\n".join(lines), "why", lang, events=[card], chart=chart,
                         links=[{"label": words["open"].format(id=event["event_id"]), "url": card["url"]}],
                         suggestions=self._suggestions(lang), context_event_id=event["event_id"],
                         data={"event_id": event["event_id"], "risk_score": info["risk_score"]})

    def _movement(self, lang: str, folded: str, original: str, ctx: str | None) -> ChatReply:
        event, note = self._resolve_event(lang, original, ctx)
        words = TEXT[lang]
        if event is None:
            return ChatReply(note, "movement", lang, suggestions=self._suggestions(lang))
        timeline = insights.event_timeline(self.store, event["event_id"])
        assert timeline is not None
        movement = timeline["movement"]
        card = self._card(event, lang)
        win = self._duration(lang, insights.PRE_FALL_WINDOW_MS / 1000)
        link = [{"label": words["open"].format(id=event["event_id"]), "url": card["url"]}]
        if not movement["has_data"]:
            reason = (words["move_reason_few"].format(win=win)
                      if movement.get("reason") == "too_few_motion_samples" else words["move_reason_no_telemetry"])
            text = words["move_none"].format(id=event["event_id"], reason=reason)
            return ChatReply(text, "movement", lang, events=[card], links=link, suggestions=self._suggestions(lang),
                             context_event_id=event["event_id"], data={"has_data": False})
        key = {"active": "move_yes", "light": "move_light", "still": "move_still"}[movement["level"]]
        lines = [words[key].format(win=win, mean=f"{movement['mean_motion']:.3f}", frac=round(movement["moving_fraction"] * 100),
                                   active=insights.ACTIVE_THRESHOLD, still=insights.STILL_THRESHOLD)]
        if movement["dominant_activity"]:
            lines.append(words["move_activity"].format(activity=movement["dominant_activity"]))
        if note:
            lines.append(note)
        chart = {
            "type": "line",
            "title": "Movement before the fall" if lang == "en" else "Chuyển động trước khi ngã",
            "xlabel": "s", "points": [{"x": p["rel_s"], "y": p["motion"]} for p in movement["series"]],
            "thresholds": [{"y": insights.STILL_THRESHOLD, "label": "still"},
                           {"y": insights.ACTIVE_THRESHOLD, "label": "active"}],
        }
        return ChatReply("\n".join(lines), "movement", lang, events=[card], links=link, chart=chart,
                         suggestions=self._suggestions(lang), context_event_id=event["event_id"],
                         data={"has_data": True, "level": movement["level"], "mean_motion": movement["mean_motion"]})

    def _summary(self, lang: str, folded: str, original: str, _ctx: str | None) -> ChatReply:
        window = self._range(folded, default_hours=24)
        now = self._now()
        since = window.since or now - timedelta(hours=24)
        span_hours = ((window.until or now) - since).total_seconds() / 3600
        bucket = "day" if span_hours > 72 else "hour"
        data = insights.overview(self.store, since=since, until=window.until or now, bucket=bucket)
        words = TEXT[lang]
        kpi = data["kpis"]
        label = window.label[lang]
        plural = "" if kpi["total"] == 1 else "s"
        if kpi["total"] == 0:
            return ChatReply(words["summary_quiet"].format(range=label), "summary", lang,
                             links=[{"label": words["analytics"], "url": "/analytics"}],
                             suggestions=self._suggestions(lang), data=data)
        facts = [words["summary_high"].format(n=kpi["high_risk"]), words["summary_unack"].format(n=kpi["unacknowledged"])]
        if kpi["false_alarms"]:
            facts.append(words["summary_false"].format(n=kpi["false_alarms"]))
        if kpi["true_falls"]:
            facts.append(words["summary_true"].format(n=kpi["true_falls"]))
        lines = [words["summary_head"].format(range=label, total=kpi["total"], plural=plural) + " " + ", ".join(facts) + "."]
        if kpi["avg_response_seconds"] is not None:
            lines.append(words["summary_resp"].format(avg=self._duration(lang, kpi["avg_response_seconds"]),
                                                      med=self._duration(lang, kpi["median_response_seconds"])))
        if data["busiest_bucket"]:
            lines.append(words["summary_busy"].format(bucket=words["bucket_" + bucket], label=data["busiest_bucket"]["label"],
                                                      count=data["busiest_bucket"]["count"],
                                                      plural="" if data["busiest_bucket"]["count"] == 1 else "s"))
        if data["calls"]:
            calls = words["calls_join"].join(f"{n} {CALL_VI.get(s, s) if lang == 'vi' else s.lower()}"
                                             for s, n in data["calls"].items())
            lines.append(words["summary_calls"].format(calls=calls))
        open_ids = data["unacknowledged_events"]
        cards = [self._card(e, lang) for e in (self.store.get_event(i) for i in open_ids[-5:]) if e]
        chart = {
            "type": "stacked", "title": "Events per " + bucket if lang == "en" else
            ("Sự kiện theo ngày" if bucket == "day" else "Sự kiện theo giờ"),
            "items": [{"label": s["label"], "HIGH": s["HIGH"], "MEDIUM": s["MEDIUM"], "LOW": s["LOW"]}
                      for s in data["series"]],
        }
        links = [{"label": words["open"].format(id=c["event_id"]), "url": c["url"]} for c in cards]
        links.append({"label": words["analytics"], "url": f"/analytics?hours={max(1, round(span_hours))}"})
        return ChatReply("\n".join(lines), "summary", lang, events=cards, links=links, chart=chart,
                         suggestions=self._suggestions(lang), data=data)

    def _calls(self, lang: str, folded: str, original: str, _ctx: str | None) -> ChatReply:
        window = self._range(folded, default_hours=24 * 7)
        calls = self.store.list_calls(limit=200, since=window.since)
        words = TEXT[lang]
        label = window.phrase[lang] or window.label[lang]
        if not calls:
            return ChatReply(words["calls_none"].format(range=label), "calls", lang,
                             suggestions=self._suggestions(lang), data={"total": 0})
        counts: dict[str, int] = {}
        for call in calls:
            counts[call["status"]] = counts.get(call["status"], 0) + 1
        summary = words["calls_join"].join(f"{n} {CALL_VI.get(s, s) if lang == 'vi' else s.lower()}"
                                           for s, n in counts.items())
        # Several calls may belong to one fall; event cards are distinct from call counts.
        event_ids = list(dict.fromkeys(call["event_id"] for call in calls))[:3]
        cards = [self._card(e, lang) for e in (self.store.get_event(event_id)
                                             for event_id in event_ids) if e]
        return ChatReply(words["calls"].format(range=label, summary=summary), "calls", lang, events=cards,
                         links=[{"label": words["open"].format(id=c["event_id"]), "url": c["url"]} for c in cards],
                         suggestions=self._suggestions(lang), data={"total": len(calls), "by_status": counts})

    # -- small formatting helpers ----------------------------------------------------------
    @staticmethod
    def _score(card: dict[str, Any], plain: bool = False) -> str:
        score = card.get("risk_score")
        if score is None:
            return "—" if plain else ""
        return f"{score:.0f}" if plain else f"({score:.0f}/100)"

    def _ack_text(self, lang: str, card: dict[str, Any]) -> str:
        if card["acknowledged"]:
            return TEXT[lang]["ack_yes"].format(by=card["ack_by"] or "—", status=card["ack_status"])
        return TEXT[lang]["ack_no"]

    @staticmethod
    def _risk_chart(lang: str, cards: list[dict[str, Any]]) -> dict[str, Any] | None:
        scored = [c for c in cards if c["risk_score"] is not None]
        if len(scored) < 2:
            return None
        return {"type": "bars", "title": "Risk score per event" if lang == "en" else "Điểm rủi ro theo sự kiện",
                "items": [{"label": c["time"], "value": c["risk_score"], "href": c["url"], "level": c["risk_level"]}
                          for c in scored]}


def _public(filters: dict[str, Any]) -> dict[str, Any]:
    return {key: (value.isoformat() if isinstance(value, datetime) else value) for key, value in filters.items()}
