"use strict";

// Each editor owns its own attachments, including while borrowed by the reader.
const SessionHubInput = (() => {
  const tr = typeof module === "object" && module.exports
    ? require("./i18n.js").tr : SessionHubLanguage.tr;
  const limit = 20 * 1024 * 1024;
  const types = ["image/png", "image/jpeg", "image/webp"];
  const formatError = () => tr("请使用有效的 PNG、JPEG 或 WebP 图片。");
  function plainEnter(e) {
    return (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.ctrlKey &&
      !e.altKey &&
      !e.metaKey &&
      !e.isComposing &&
      e.keyCode !== 229 &&
      !e.defaultPrevented
    );
  }
  function check(files, count, bytes) {
    if (
      files.length + count > 6 ||
      files.reduce((n, f) => n + f.size, bytes) > limit
    )
      return tr("一次最多 6 张图片，合计不超过 20 MB。");
    return files.some((f) => !types.includes(f.type) || !f.size)
      ? formatError()
      : "";
  }
  function mount(editor, box, changed, submit, feedback) {
    const add = editor.querySelector(".addPicture"),
      picker = editor.querySelector(".imagePicker"),
      strip = editor.querySelector(".pictures");
    let entries = [],
      locked = false,
      disposed = false,
      composing = false,
      committedAt = -Infinity;
    function display() {
      strip.replaceChildren(
        ...entries.map((item, i) => {
          const thumb = document.createElement("div");
          thumb.className = "thumb";
          if (item.url) thumb.append(item.img);
          else thumb.textContent = "…";
          const remove = document.createElement("button");
          remove.type = "button";
          remove.textContent = "×";
          remove.title = tr("移除第 {n} 张图片", { n: i + 1 });
          remove.setAttribute("aria-label", remove.title);
          remove.disabled = locked;
          remove.onclick = () => {
            if (locked || disposed) return;
            entries = entries.filter((x) => x !== item);
            item.reader?.abort();
            display();
            changed();
            box.focus({ preventScroll: true });
          };
          thumb.append(remove);
          return thumb;
        }),
      );
      strip.hidden = !entries.length;
    }
    function read(item, file) {
      return new Promise((resolve, reject) => {
        const reader = (item.reader = new FileReader());
        reader.onload = () => {
          item.reader = null;
          if (!entries.includes(item)) return resolve();
          const img = (item.img = new Image());
          img.alt = tr("待发送图片");
          item.name = file.name;
          img.title = item.name || tr("粘贴的图片");
          img.src = reader.result;
          img.decode().then(() => {
            if (entries.includes(item)) item.url = img.src;
            resolve();
          }, reject);
        };
        reader.onerror = reject;
        reader.onabort = () => resolve();
        reader.readAsDataURL(file);
      });
    }
    function addFiles(files) {
      if (!files.length || locked || disposed) return;
      const problem = check(
        files,
        entries.length,
        entries.reduce((n, e) => n + e.size, 0),
      );
      if (problem) return feedback(problem);
      const batch = files.map((f) => ({ size: f.size }));
      entries.push(...batch);
      const ready = Promise.all(
        batch.map((item, index) => read(item, files[index])),
      )
        .then(
          () => true,
          () => false,
        )
        .then((ok) => {
          if (disposed || !batch.some((item) => entries.includes(item)))
            return false;
          if (!ok) entries = entries.filter((item) => !batch.includes(item));
          display();
          changed();
          if (!ok) feedback(formatError());
          return ok;
        });
      for (const item of batch) item.ready = ready;
      display();
      changed();
      box.focus({ preventScroll: true });
    }
    add.onclick = () => {
      if (!locked && !disposed) picker.click();
    };
    picker.onchange = () => {
      const files = Array.from(picker.files);
      picker.value = "";
      addFiles(files);
    };
    box.addEventListener("paste", (e) => {
      const files = Array.from(e.clipboardData?.files || []);
      if (!files.length) return;
      e.preventDefault();
      addFiles(files);
    });
    for (const name of ["dragover", "drop"])
      editor.addEventListener(name, (e) => {
        if (!e.dataTransfer?.types.includes("Files")) return;
        e.preventDefault();
        e.stopPropagation();
        if (name === "drop") {
          editor.classList.remove("dragging");
          addFiles(Array.from(e.dataTransfer.files));
        } else {
          e.dataTransfer.dropEffect = locked ? "none" : "copy";
          if (!locked) editor.classList.add("dragging");
        }
      });
    editor.addEventListener("dragleave", (e) => {
      if (!editor.contains(e.relatedTarget))
        editor.classList.remove("dragging");
    });
    box.addEventListener("compositionstart", () => {
      composing = true;
    });
    box.addEventListener("compositionend", () => {
      composing = false;
      committedAt = performance.now();
    });
    box.addEventListener("keydown", (e) => {
      if (!plainEnter(e) || composing) return;
      e.preventDefault();
      if (e.repeat || locked || performance.now() - committedAt < 65) return;
      submit();
    });
    function clear() {
      const old = entries;
      entries = [];
      for (const item of old) item.reader?.abort();
      picker.value = "";
      strip.replaceChildren();
      strip.hidden = true;
    }
    return {
      get has() {
        return entries.length > 0;
      },
      get loading() {
        return entries.some((i) => !i.url);
      },
      relabel() {
        entries.forEach(({ img, name }) => {
          if (!img) return;
          img.alt = tr("待发送图片");
          img.title = name || tr("粘贴的图片");
        });
        display();
      },
      lock(value) {
        locked = box.readOnly = add.disabled = picker.disabled = value;
        for (const b of strip.querySelectorAll("button")) b.disabled = value;
      },
      async collect() {
        const snapshot = entries.slice();
        if (
          !(await Promise.all(snapshot.map((i) => i.ready))).every(Boolean) ||
          disposed ||
          snapshot.length !== entries.length ||
          snapshot.some((item, i) => !item.url || item !== entries[i])
        )
          return null;
        return snapshot.map((i) => i.url);
      },
      clear,
      dispose() {
        disposed = true;
        clear();
      },
    };
  }
  return { mount, plainEnter, check };
})();
if (typeof module === "object" && module.exports) module.exports = SessionHubInput;
else {
  // A misplaced file must not replace the app and discard all other drafts.
  for (const name of ["dragover", "drop"])
    document.addEventListener(name, (e) => {
      if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
    });
}
