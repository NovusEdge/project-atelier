import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

/** A live page keeps its last data when a poll fails, so without this line it looks current. */
export function PollError({ error }: { error: Error | null }) {
  if (!error) return null;
  return (
    <p data-section="poll-error" className="err max-w-[72ch] wrap-anywhere">
      The page could not ask the node again: {error.message} It keeps trying.
    </p>
  );
}

type Props = {
  what: "project" | "session";
  name: string;
  archived: boolean;
  rename: (name: string) => Promise<unknown>;
  setArchived: (archived: boolean) => Promise<unknown>;
  remove: () => Promise<unknown>;
};

/** Rename, archive and delete, for a project or a session. The API refuses to delete one while a
 * run or a turn of the lead is in progress, and the refusal is shown here. */
export function Manage({ what, name, archived, rename, setArchived, remove }: Props) {
  const [renaming, setRenaming] = useState(false);
  const action = useMutation({ mutationFn: (act: () => Promise<unknown>) => act() });
  const confirmDelete = () => {
    const sure = window.confirm(
      `Delete this ${what} and everything in it, runs and their events included? This cannot be undone.`,
    );
    if (sure) action.mutate(remove);
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const next = String(new FormData(event.currentTarget).get("name") ?? "").trim();
    if (next) action.mutate(() => rename(next), { onSuccess: () => setRenaming(false) });
  };
  return (
    <div data-section="manage" className="grid grid-cols-1 gap-2">
      {renaming ? (
        <form onSubmit={submit} className="flex flex-wrap gap-2">
          <input
            className="input"
            name="name"
            aria-label={`New name of the ${what}`}
            defaultValue={name}
            maxLength={200}
            required
          />
          <button type="submit" className="btn" disabled={action.isPending}>
            Save
          </button>
          <button type="button" className="btn light" onClick={() => setRenaming(false)}>
            Cancel
          </button>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn light" onClick={() => setRenaming(true)}>
            Rename
          </button>
          <button
            type="button"
            className="btn light"
            disabled={action.isPending}
            onClick={() => action.mutate(() => setArchived(!archived))}
          >
            {archived ? "Unarchive" : "Archive"}
          </button>
          <button
            type="button"
            className="btn light"
            disabled={action.isPending}
            onClick={confirmDelete}
          >
            Delete
          </button>
        </div>
      )}
      {action.error && <p className="err">{action.error.message}</p>}
    </div>
  );
}
