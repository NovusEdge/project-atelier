/** What a route shows when its data cannot be read. The message names the cause, such as the format version. */
export function ErrorPage({ title, error }: { title: string; error: unknown }) {
  return (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-4 pt-28">
        <h1 className="text-4xl">{title}</h1>
        <p className="err">{error instanceof Error ? error.message : String(error)}</p>
      </div>
    </div>
  );
}
