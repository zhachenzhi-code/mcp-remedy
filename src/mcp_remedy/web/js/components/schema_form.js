/** JSON Schema auto-form generator with bidirectional Form <-> Raw JSON sync. */

import { esc } from "../dom.js";
import { t } from "../i18n.js";

function primaryType(schema) {
  if (!schema || typeof schema !== "object") return "string";
  if (Array.isArray(schema.enum) && schema.enum.length) return "enum";
  if (Array.isArray(schema.type)) {
    return schema.type.find((item) => item !== "null") || "string";
  }
  if (schema.type) return schema.type;
  if (schema.properties) return "object";
  if (schema.items) return "array";
  return "string";
}

function defaultForSchema(schema) {
  if (!schema || typeof schema !== "object") return undefined;
  if (schema.default !== undefined && typeof schema.default !== "string") {
    return structuredClone(schema.default);
  }
  if (typeof schema.default === "string" && !schema.default.includes("REDACTED")) {
    return schema.default;
  }
  const kind = primaryType(schema);
  if (kind === "boolean") return false;
  if (kind === "object") {
    const out = {};
    for (const [key, prop] of Object.entries(schema.properties || {})) {
      const def = defaultForSchema(prop);
      if (def !== undefined) out[key] = def;
    }
    return out;
  }
  return undefined;
}

export function createSchemaForm(container, inputSchema, initialValue = null, options = {}) {
  const schema = inputSchema && typeof inputSchema === "object" ? inputSchema : { type: "object" };
  const onChangeCallback = typeof options?.onChange === "function" ? options.onChange : null;
  let mode = options?.initialMode === "json" ? "json" : "form";
  let value = initialValue && typeof initialValue === "object" && !Array.isArray(initialValue)
    ? structuredClone(initialValue)
    : (defaultForSchema(schema) || {});
  let jsonDraft = typeof options?.initialJsonDraft === "string"
    ? options.initialJsonDraft
    : JSON.stringify(value, null, 2);
  let jsonError = "";

  function notify() {
    if (onChangeCallback) {
      onChangeCallback(structuredClone(value), mode, jsonDraft);
    }
  }

  function renderField(name, prop, current, requiredSet, onChange) {
    const kind = primaryType(prop);
    const wrap = document.createElement("div");
    wrap.className = "field";

    const label = document.createElement("div");
    label.className = "field-label";
    const reqBadge = requiredSet.has(name) ? `<span class="pill err">${esc(t("required"))}</span>` : "";
    label.innerHTML = `<span class="mono">${esc(name)} <span class="muted small">(${esc(kind)})</span></span>${reqBadge}`;
    wrap.appendChild(label);

    if (prop.description) {
      const help = document.createElement("div");
      help.className = "field-help";
      help.textContent = prop.description;
      wrap.appendChild(help);
    }

    if (kind === "enum") {
      const select = document.createElement("select");
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "—";
      select.appendChild(blank);
      for (const opt of prop.enum) {
        const option = document.createElement("option");
        option.value = JSON.stringify(opt);
        option.textContent = String(opt);
        if (current === opt) option.selected = true;
        select.appendChild(option);
      }
      select.onchange = () => onChange(select.value ? JSON.parse(select.value) : undefined);
      wrap.appendChild(select);
      return wrap;
    }

    if (kind === "boolean") {
      const row = document.createElement("label");
      row.className = "checkbox-row";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = Boolean(current);
      box.onchange = () => onChange(box.checked);
      row.appendChild(box);
      row.appendChild(document.createTextNode(prop.title || name));
      wrap.appendChild(row);
      return wrap;
    }

    if (kind === "number" || kind === "integer") {
      const input = document.createElement("input");
      input.type = "number";
      input.step = kind === "integer" ? "1" : "any";
      if (typeof prop.minimum === "number") input.min = String(prop.minimum);
      if (typeof prop.maximum === "number") input.max = String(prop.maximum);
      if (typeof current === "number") input.value = String(current);
      input.oninput = () => {
        if (input.value === "") return onChange(undefined);
        const parsed = kind === "integer" ? parseInt(input.value, 10) : Number(input.value);
        if (Number.isFinite(parsed)) onChange(parsed);
      };
      wrap.appendChild(input);
      return wrap;
    }

    if (kind === "array") {
      const arr = Array.isArray(current) ? [...current] : [];
      const itemSchema = prop.items && typeof prop.items === "object" ? prop.items : { type: "string" };
      const itemKind = primaryType(itemSchema);
      const list = document.createElement("div");
      list.className = "kv-list";

      const redraw = () => {
        list.innerHTML = "";
        arr.forEach((item, idx) => {
          const row = document.createElement("div");
          row.className = "arg-row";
          const input = document.createElement("input");
          input.type = itemKind === "number" || itemKind === "integer" ? "number" : "text";
          input.className = "mono";
          input.value = typeof item === "object" ? JSON.stringify(item) : String(item ?? "");
          input.oninput = () => {
            if (itemKind === "integer") arr[idx] = parseInt(input.value, 10) || 0;
            else if (itemKind === "number") arr[idx] = Number(input.value) || 0;
            else if (itemKind === "object") {
              try {
                arr[idx] = JSON.parse(input.value);
              } catch {}
            } else {
              arr[idx] = input.value;
            }
            onChange([...arr]);
          };
          const del = document.createElement("button");
          del.type = "button";
          del.className = "btn sm danger";
          del.textContent = "✕";
          del.onclick = () => {
            arr.splice(idx, 1);
            onChange(arr.length ? [...arr] : undefined);
            redraw();
          };
          row.appendChild(input);
          row.appendChild(del);
          list.appendChild(row);
        });
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "btn sm";
        addBtn.textContent = t("addItem");
        addBtn.onclick = () => {
          arr.push(itemKind === "number" || itemKind === "integer" ? 0 : itemKind === "object" ? {} : "");
          onChange([...arr]);
          redraw();
        };
        list.appendChild(addBtn);
      };
      redraw();
      wrap.appendChild(list);
      return wrap;
    }

    if (kind === "object" && prop.properties && Object.keys(prop.properties).length) {
      const box = document.createElement("div");
      box.className = "schema-group form-grid";
      const obj = current && typeof current === "object" && !Array.isArray(current) ? { ...current } : {};
      const nestedReq = new Set(Array.isArray(prop.required) ? prop.required : []);
      for (const [childKey, childSchema] of Object.entries(prop.properties)) {
        box.appendChild(
          renderField(childKey, childSchema, obj[childKey], nestedReq, (childVal) => {
            if (childVal === undefined) delete obj[childKey];
            else obj[childKey] = childVal;
            onChange(Object.keys(obj).length ? { ...obj } : undefined);
          }),
        );
      }
      wrap.appendChild(box);
      return wrap;
    }

    if (kind === "object") {
      const area = document.createElement("textarea");
      area.className = "mono";
      area.rows = 3;
      area.placeholder = "{}";
      area.value = current !== undefined ? JSON.stringify(current, null, 2) : "";
      area.oninput = () => {
        if (!area.value.trim()) return onChange(undefined);
        try {
          onChange(JSON.parse(area.value));
        } catch {}
      };
      wrap.appendChild(area);
      return wrap;
    }

    const input = document.createElement("input");
    input.type = "text";
    input.value = typeof current === "string" ? current : "";
    if (prop.format) input.placeholder = prop.format;
    input.oninput = () => onChange(input.value === "" && !requiredSet.has(name) ? undefined : input.value);
    wrap.appendChild(input);
    return wrap;
  }

  function render() {
    container.innerHTML = "";
    const switcher = document.createElement("div");
    switcher.className = "subtabs";
    const btnForm = document.createElement("button");
    btnForm.type = "button";
    btnForm.className = "subtab" + (mode === "form" ? " active" : "");
    btnForm.textContent = t("formMode");
    btnForm.onclick = () => {
      if (mode === "json") {
        try {
          const parsed = JSON.parse(jsonDraft || "{}");
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            throw new Error("Arguments must be a JSON object.");
          }
          value = parsed;
          jsonError = "";
        } catch (err) {
          jsonError = err.message;
          render();
          return;
        }
      }
      mode = "form";
      notify();
      render();
    };

    const btnJson = document.createElement("button");
    btnJson.type = "button";
    btnJson.className = "subtab" + (mode === "json" ? " active" : "");
    btnJson.textContent = t("jsonMode");
    btnJson.onclick = () => {
      jsonDraft = JSON.stringify(value, null, 2);
      jsonError = "";
      mode = "json";
      notify();
      render();
    };
    switcher.appendChild(btnForm);
    switcher.appendChild(btnJson);
    container.appendChild(switcher);

    const props = schema.properties && typeof schema.properties === "object" ? schema.properties : {};
    const requiredSet = new Set(Array.isArray(schema.required) ? schema.required : []);

    if (mode === "json") {
      const area = document.createElement("textarea");
      area.className = "mono";
      area.rows = 7;
      area.spellcheck = false;
      area.value = jsonDraft;
      area.oninput = () => {
        jsonDraft = area.value;
        try {
          const parsed = JSON.parse(area.value || "{}");
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            value = parsed;
            jsonError = "";
          }
        } catch {}
        notify();
      };
      container.appendChild(area);
      if (jsonError) {
        const err = document.createElement("div");
        err.className = "error-text";
        err.textContent = jsonError;
        container.appendChild(err);
      }
      return;
    }

    if (!Object.keys(props).length) {
      const note = document.createElement("div");
      note.className = "empty-state";
      note.textContent = t("noParams");
      container.appendChild(note);
      return;
    }

    const grid = document.createElement("div");
    grid.className = "form-grid";
    for (const [key, prop] of Object.entries(props)) {
      grid.appendChild(
        renderField(key, prop, value[key], requiredSet, (nextVal) => {
          if (nextVal === undefined) delete value[key];
          else value[key] = nextVal;
          jsonDraft = JSON.stringify(value, null, 2);
          notify();
        }),
      );
    }
    container.appendChild(grid);
  }

  render();

  return {
    getValue() {
      if (mode === "json") {
        const parsed = JSON.parse(jsonDraft || "{}");
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("Tool arguments must be a JSON object.");
        }
        value = parsed;
      }
      notify();
      return structuredClone(value);
    },
  };
}
