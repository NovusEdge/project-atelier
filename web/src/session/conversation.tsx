import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { FormEvent } from "react";
import { leadSessionQuery, type Said, type SessionOut, say } from "../api/client";
import { Markdown } from "../run/markdown";
import { splitConversation } from "./state";

const WHO: Record<Said["kind"], string> = {
  owner: "You",
  lead: "Lead",
  event: "Atelier",
  tool: "Tool call",
  note: "Note",
};

function Line({ line, known }: { line: Said; known: ReadonlyMap<string, string> }) {
  const failed = line.kind === "note" && line.text.startsWith("The turn failed");
  return (
    <li data-kind={line.kind} className="grid grid-cols-1 gap-1">
      <p className="label text-ink-3">{WHO[line.kind]}</p>
      {line.kind === "lead" ? (
        <Markdown text={line.text} known={known} />
      ) : failed ? (
        <p className="err max-w-[72ch] whitespace-pre-wrap wrap-anywhere">
          {line.text} Send another message to try again: the lead gets the unanswered ones too.
        </p>
      ) : (
        <p
          className={
            line.kind === "tool"
              ? "break-all font-mono text-[15px] text-ink-2"
              : "max-w-[72ch] whitespace-pre-wrap wrap-anywhere"
          }
        >
          {line.text}
        </p>
      )}
    </li>
  );
}

function Lines({ lines, known }: { lines: Said[]; known: ReadonlyMap<string, string> }) {
  return (
    <ol className="grid grid-cols-1 gap-6">
      {lines.map((line, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: a line has no id and holds no state
        <Line key={i} line={line} known={known} />
      ))}
    </ol>
  );
}

type Props = {
  session: SessionOut;
  /** What a citation in the lead's text shows in its place: the value a run recorded for a metric
   * token. The lead writes a result as its token and never as a number. */
  known: ReadonlyMap<string, string>;
  /** The last poll failed, so `session.working` may be out of date. */
  stale: boolean;
};

/** The session's conversation. While the lead works on a turn, what arrives meanwhile waits in
 * the inbox and opens the next turn, so it is shown below the turn in progress. */
export function Conversation({ session, known, stale }: Props) {
  const { taken, waiting } = splitConversation(session.conversation);
  return (
    <section data-section="conversation" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Conversation</h2>
      {session.conversation.length === 0 && (
        <p className="text-ink-3">Nothing has been said yet. Ask the lead a question below.</p>
      )}
      <Lines lines={taken} known={known} />
      {session.working && !stale && (
        <p data-section="working" className="confirm max-w-[72ch]">
          <span className="dot" />
          The lead is working on its turn. A turn takes one to several minutes, and this page
          updates by itself.
        </p>
      )}
      {waiting.length > 0 && (
        <div data-section="waiting" className="grid grid-cols-1 gap-4">
          <p className="label text-ink-3">Waiting for the lead's next turn</p>
          <Lines lines={waiting} known={known} />
        </div>
      )}
      {!session.archived && <MessageForm session={session} />}
    </section>
  );
}

function MessageForm({ session }: { session: SessionOut }) {
  const queryClient = useQueryClient();
  const send = useMutation({
    mutationFn: (text: string) => say(session.id, text),
    onSuccess: (next) => queryClient.setQueryData(leadSessionQuery(session.id).queryKey, next),
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const text = String(new FormData(form).get("text") ?? "").trim();
    if (text) send.mutate(text, { onSuccess: () => form.reset() });
  };
  return (
    <form data-section="message" onSubmit={submit} className="grid max-w-[72ch] grid-cols-1 gap-2">
      <textarea
        className="input"
        name="text"
        aria-label="Message to the lead"
        rows={3}
        maxLength={8000}
        required
      />
      {session.working && (
        <p className="label text-ink-3">The lead reads this when its current turn ends.</p>
      )}
      <button type="submit" className="btn" disabled={send.isPending}>
        Send
      </button>
      {send.error && <p className="err">{send.error.message}</p>}
    </form>
  );
}
