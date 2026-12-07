// Writes src/api/schema.gen.ts, the types of the node's API, from the repository's openapi.json.
// `pnpm types` runs it; `just openapi` writes openapi.json from the API's own models.
import { readFileSync, writeFileSync } from "node:fs";
import { compile } from "json-schema-to-typescript";

const openapi = JSON.parse(readFileSync(new URL("../../openapi.json", import.meta.url), "utf8"));
// json-schema-to-typescript resolves a $ref only inside the schema it compiles.
const schemas = JSON.parse(
  JSON.stringify(openapi.components.schemas).replaceAll("#/components/schemas/", "#/$defs/"),
);
for (const schema of Object.values(schemas)) {
  for (const [name, field] of Object.entries(schema.properties ?? {})) {
    // Pydantic titles every field, and json-schema-to-typescript would make each title a type.
    delete field.title;
    // FastAPI sends every field of a response, defaults included, so none of them is optional.
    // A request built from these types names them too, which the API accepts.
    if ("default" in field && !schema.required?.includes(name)) {
      schema.required = [...(schema.required ?? []), name];
    }
  }
}
const types = await compile({ title: "Api", type: "object", $defs: schemas }, "Api", {
  bannerComment: "/* Generated from openapi.json by pnpm types. Do not edit. */",
  additionalProperties: false,
  unreachableDefinitions: true,
});
writeFileSync(new URL("../src/api/schema.gen.ts", import.meta.url), types);
