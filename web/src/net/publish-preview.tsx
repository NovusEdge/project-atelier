import type { Preview } from "./node";

/** Offered with none chosen: the project has not settled on a default licence. */
export const LICENCES = [
  { id: "CC0-1.0", name: "CC0 1.0: no rights reserved" },
  { id: "CC-BY-4.0", name: "CC BY 4.0: credit the publisher" },
  { id: "CC-BY-SA-4.0", name: "CC BY-SA 4.0: credit the publisher and share alike" },
] as const;

/** Whether the node's preview names an offered licence, the node's account and a creation time.
 * The licence is the node's word, so the app does not trust it to be one it offers. */
export function isChosen(p: Preview): boolean {
  return LICENCES.some((licence) => licence.id === p.license) && !!p.node && !!p.created_at;
}

export const WITHDRAWAL_RULE =
  "If you delete this run later, the record keeps a stub with what a reproduction needs: the question, the plan and its pass rules, the commands and code, the sources as links and hashes, the harness and models, and the metrics and verdicts. The events, the report, board posts, quoted passages and media are removed. If you delete your account, the stub stops naming you.";

export function tooLarge(p: Preview, limit: number | null): string[] {
  return limit === null ? [] : p.files.filter((f) => f.bytes > limit).map((f) => f.path);
}

function size(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 ** 2).toFixed(1)} MB`;
}

type Props = {
  preview: Preview;
  limit: number | null;
  onLicense: (id: string) => void;
  busy: boolean;
  /** Set once a record is written under this licence: the radios stay fixed. */
  locked?: boolean;
};

/** What publishing makes public, the licence choice, and the rule for withdrawing. */
export function PublishPreview({ preview: p, limit, onLicense, busy, locked = false }: Props) {
  const large = tooLarge(p, limit);
  return (
    <div className="grid grid-cols-1 gap-10">
      <section data-section="files" className="grid grid-cols-1 gap-2">
        <h2 className="text-3xl">What becomes public</h2>
        <ul className="grid grid-cols-1 gap-0">
          {p.files.map((f) => (
            <li key={f.path} className="row">
              <span className="break-all">{f.path}</span>
              <span className="label tabular-nums text-ink-3">{size(f.bytes)}</span>
            </li>
          ))}
        </ul>
        <p className="label text-ink-3">
          {size(p.total_bytes)} in all
          {limit === null ? "" : `; your PDS takes files of up to ${size(limit)} each`}
        </p>
        {large.length > 0 && <p className="err">Too large for your PDS: {large.join(", ")}</p>}
      </section>
      {p.left_out.length > 0 && (
        <section data-section="left-out" className="grid grid-cols-1 gap-2">
          <h2 className="text-3xl">Left out</h2>
          <p className="max-w-[72ch] text-ink-2">
            The node did not put these in the bundle. A setting the report states from a file left
            out here makes the evidence gate refuse the run.
          </p>
          <ul className="grid grid-cols-1 gap-0">
            {p.left_out.map((line) => (
              <li key={line} className="row break-all">
                {line}
              </li>
            ))}
          </ul>
        </section>
      )}
      <fieldset
        data-section="licence"
        className="grid grid-cols-1 gap-2"
        disabled={busy || locked || p.published !== null}
      >
        <legend className="text-3xl">Licence</legend>
        <p className="text-ink-2">The licence cannot change after the run is published.</p>
        {locked && (
          <p className="text-ink-2">
            A record was already written under this licence, so it stays until the node has attested
            that record.
          </p>
        )}
        <div className="choices">
          {LICENCES.map((licence) => (
            <label key={licence.id} className="choice">
              <input
                type="radio"
                name="licence"
                value={licence.id}
                checked={p.license === licence.id}
                onChange={() => onLicense(licence.id)}
              />
              <span>{licence.name}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <section data-section="withdrawal" className="grid grid-cols-1 gap-2">
        <h2 className="text-3xl">If you withdraw it</h2>
        <p className="max-w-[72ch] text-ink-2">{WITHDRAWAL_RULE}</p>
      </section>
    </div>
  );
}
