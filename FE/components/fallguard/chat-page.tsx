"use client";

import { FormEvent, useRef, useState } from "react";
import Link from "next/link";
import { Bot, Database, Send, ShieldCheck, UserRound } from "lucide-react";
import { Button, ErrorNotice, PageHeader } from "@/components/ui";
import { type ChatReply, fallguardRequest } from "@/lib/fallguard";

type Message = { id: number; role: "bot" | "user"; text: string; reply?: ChatReply };

const DEFAULT_SUGGESTIONS = [
  "Cho tôi xem tất cả sự kiện nguy cơ cao hôm nay.",
  "Sự kiện nào chưa được xác nhận?",
  "Vì sao cảnh báo này được kích hoạt?",
  "Người đó có di chuyển trước khi ngã không?",
  "Tóm tắt 24 giờ qua.",
];

function nativeLink(url: string) {
  if (url.startsWith("/analytics")) return "/giam-sat/phan-tich";
  if (url.startsWith("/ask")) return "/giam-sat/hoi-dap";
  const event = url.match(/^\/event\/([^/?#]+)/);
  return event ? `/giam-sat/phan-tich?event=${encodeURIComponent(event[1])}` : "/giam-sat";
}

function MessageText({ text }: { text: string }) {
  return <>{text.split("\n").filter(Boolean).map((line, index) => {
    const content = line.replace(/^-\s*/, "").replace(/\*\*/g, "");
    return <p className={line.startsWith("- ") ? "fallguard-message__list-item" : undefined} key={index}>{content}</p>;
  })}</>;
}

export function FallGuardChatPage() {
  const nextId = useRef(2);
  const [messages, setMessages] = useState<Message[]>([{
    id: 1,
    role: "bot",
    text: "Xin chào! Tôi trả lời từ dữ liệu thật trong database FallGuard. Bạn có thể chọn một câu hỏi gợi ý hoặc tự nhập câu hỏi.",
  }]);
  const [suggestions, setSuggestions] = useState(DEFAULT_SUGGESTIONS);
  const [input, setInput] = useState("");
  const [contextEvent, setContextEvent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function ask(question: string) {
    const message = question.trim();
    if (!message || loading) return;
    setInput("");
    setError("");
    setLoading(true);
    setMessages((current) => [...current, { id: nextId.current++, role: "user", text: message }]);
    try {
      const reply = await fallguardRequest<ChatReply>("/v1/chat", {
        method: "POST",
        body: JSON.stringify({ message, event_id: contextEvent }),
      });
      setMessages((current) => [...current, { id: nextId.current++, role: "bot", text: reply.text, reply }]);
      setSuggestions(reply.suggestions?.length ? reply.suggestions : DEFAULT_SUGGESTIONS);
      if (reply.context_event_id) setContextEvent(reply.context_event_id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không thể gửi câu hỏi tới FallGuard");
    } finally {
      setLoading(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void ask(input);
  }

  return (
    <div className="fallguard-native">
      <PageHeader title="Hỏi FallGuard" description="Đặt câu hỏi bằng tiếng Việt hoặc tiếng Anh; câu trả lời được tính trực tiếp từ dữ liệu sự kiện." />
      {error ? <ErrorNotice message={error} /> : null}
      <div className="fallguard-chat-layout">
        <section className="fallguard-card fallguard-chat" aria-label="Hỏi FallGuard">
          {contextEvent ? <div className="fallguard-chat-context">Đang hỏi về <strong>{contextEvent}</strong><button onClick={() => setContextEvent(null)}>Bỏ ngữ cảnh</button></div> : null}
          <div className="fallguard-chat-log" role="log" aria-live="polite">
            {messages.map((message) => (
              <article className={`fallguard-message fallguard-message--${message.role}`} key={message.id}>
                <span className="fallguard-message__icon">{message.role === "bot" ? <Bot size={17} /> : <UserRound size={17} />}</span>
                <div>
                  <MessageText text={message.text} />
                  {message.reply?.events?.length ? <div className="fallguard-chat-events">{message.reply.events.map((item) => (
                    <Link key={item.event_id} href={`/giam-sat/phan-tich?event=${encodeURIComponent(item.event_id)}`}>
                      <span><strong>{item.event_id}</strong><small>{item.time ?? "—"} · {item.camera_id ?? "—"}</small></span>
                      <span className={`fallguard-risk fallguard-risk--${String(item.risk_level ?? "low").toLowerCase()}`}>{item.risk_level ?? "—"}</span>
                    </Link>
                  ))}</div> : null}
                  {message.reply?.links?.length ? <div className="fallguard-chat-links">{message.reply.links.map((item) => <Link key={`${item.label}-${item.url}`} href={nativeLink(item.url)}>{item.label}</Link>)}</div> : null}
                </div>
              </article>
            ))}
            {loading ? <article className="fallguard-message fallguard-message--bot"><span className="fallguard-message__icon"><Bot size={17} /></span><div><p>Đang truy vấn cơ sở dữ liệu…</p></div></article> : null}
          </div>
          <div className="fallguard-chat-suggestions">{suggestions.map((question) => <button type="button" key={question} onClick={() => void ask(question)}>{question}</button>)}</div>
          <form className="fallguard-chat-form" onSubmit={submit}>
            <input value={input} maxLength={500} onChange={(event) => setInput(event.target.value)} placeholder="Hỏi về sự kiện, rủi ro hoặc chuyển động trước khi ngã…" aria-label="Câu hỏi" />
            <Button type="submit" loading={loading} disabled={!input.trim()}><Send size={16} /> Gửi</Button>
          </form>
        </section>

        <aside className="fallguard-chat-aside">
          <section className="fallguard-card fallguard-section"><div className="fallguard-section__heading"><div><h2>Dữ liệu thật</h2><p>Mỗi câu trả lời được tạo từ các truy vấn cố định trên database FallGuard.</p></div><Database size={20} /></div><ul className="fallguard-list"><li>Sự kiện theo mức rủi ro và thời gian</li><li>Lý do cảnh báo được kích hoạt</li><li>Sự kiện chưa được xác nhận</li><li>Tóm tắt 24 giờ, tuần hoặc tháng</li></ul></section>
          <section className="fallguard-card fallguard-section"><div className="fallguard-section__heading"><div><h2>An toàn truy vấn</h2><p>Chat chỉ đọc dữ liệu và không ghép nội dung người dùng thành SQL.</p></div><ShieldCheck size={20} /></div></section>
        </aside>
      </div>
    </div>
  );
}
