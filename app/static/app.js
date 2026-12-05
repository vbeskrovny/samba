document.addEventListener("submit", (event) => {
  const question = event.target.dataset.confirm;
  if (question && !window.confirm(question)) event.preventDefault();
});

// After a change, follow the status until the samba container has applied it.
const badge = document.getElementById("status");
async function refresh() {
  try {
    const response = await fetch(badge.dataset.url);
    if (response.redirected) return location.reload();
    const status = await response.json();
    badge.textContent = status.state;
    badge.className = `status ${status.state}`;
    const box = document.getElementById("messages");
    box.replaceChildren(...status.messages.map((text) => {
      const line = document.createElement("p");
      line.className = `notice ${status.state === "failed" ? "error" : "warn"}`;
      line.textContent = text;
      return line;
    }));
    if (status.state === "pending") setTimeout(refresh, 1000);
  } catch {
    setTimeout(refresh, 3000);
  }
}
if (badge && badge.classList.contains("pending")) setTimeout(refresh, 1000);

// Folder browsers next to folder inputs. The samba container lists the folders.
const csrfToken = () => document.querySelector('input[name="csrf"]')?.value ?? "";

function setupFolderField(field) {
  const input = field.querySelector("[data-folder-input]");
  const browseButton = field.querySelector(".browse");
  const panel = field.querySelector(".browser");
  const crumbs = panel.querySelector(".crumbs");
  const note = panel.querySelector(".browser-note");
  const list = panel.querySelector(".folders");
  const creator = panel.querySelector(".new-folder");
  const newName = panel.querySelector(".new-name");
  let current = "/mnt";

  const button = (text, onClick) => {
    const element = document.createElement("button");
    element.type = "button";
    element.textContent = text;
    element.addEventListener("click", onClick);
    return element;
  };

  const setOpen = (open) => {
    panel.hidden = !open;
    browseButton.setAttribute("aria-expanded", String(open));
  };

  const showError = (text) => {
    note.className = "browser-note error";
    note.textContent = text;
  };

  async function request(url, options) {
    try {
      const response = await fetch(url, options);
      if (response.redirected) { location.reload(); return null; }
      if (!response.ok) return { error: "This page expired. Reload it and try again." };
      return await response.json();
    } catch {
      return { error: "Can't reach the GUI." };
    }
  }

  function show(answer) {
    current = answer.path;
    const parts = current.split("/").filter(Boolean);
    crumbs.replaceChildren(button("/", () => open("/")), ...parts.flatMap((part, index) => {
      const link = button(part, () => open("/" + parts.slice(0, index + 1).join("/")));
      if (index === 0) return [link];
      const separator = document.createElement("span");
      separator.textContent = "/";
      return [separator, link];
    }));
    creator.hidden = !answer.can_create;
    const skipped = answer.folders.filter((folder) => !folder.usable).length;
    note.className = "browser-note";
    note.textContent = [
      answer.folders.length ? "" : "No folders inside.",
      skipped ? `${skipped} folder(s) with unsupported characters in the name can't be shared.` : "",
      answer.more ? "Only the first folders are shown." : "",
    ].filter(Boolean).join(" ");
    list.replaceChildren(...answer.folders.map((folder) => {
      const item = document.createElement("li");
      if (folder.usable) {
        item.append(button(folder.name, () => open(`${current === "/" ? "" : current}/${folder.name}`, false)));
      } else {
        item.className = "unusable";
        item.textContent = folder.name;
        item.title = "Only letters, digits, spaces and . _ - are supported.";
      }
      return item;
    }));
  }

  async function open(path, fallback = true) {
    note.className = "browser-note";
    note.textContent = "Loading…";
    const answer = await request(`${browseButton.dataset.url}?path=${encodeURIComponent(path)}`);
    if (!answer) return;
    // A folder that doesn't exist yet: show its parent instead.
    if (answer.error && fallback && path !== "/" && path.startsWith("/")) {
      return open(path.slice(0, path.lastIndexOf("/")) || "/", true);
    }
    if (answer.error) {
      crumbs.replaceChildren();
      list.replaceChildren();
      creator.hidden = true;
      return showError(answer.error);
    }
    show(answer);
  }

  async function create() {
    const name = newName.value.trim();
    if (!name) return newName.focus();
    const body = new FormData();
    body.append("csrf", csrfToken());
    body.append("path", current);
    body.append("name", name);
    const answer = await request(panel.dataset.newUrl, { method: "POST", body });
    if (!answer) return;
    if (answer.error) return showError(answer.error);
    newName.value = "";
    show(answer);
  }

  browseButton.addEventListener("click", () => {
    setOpen(panel.hidden);
    if (!panel.hidden) open(input.value.trim().replace(/\/+$/, "") || "/mnt");
  });
  panel.querySelector(".create").addEventListener("click", create);
  newName.addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); create(); }
  });
  panel.querySelector(".use").addEventListener("click", () => {
    input.value = current;
    setOpen(false);
    input.focus();
  });
  panel.querySelector(".close").addEventListener("click", () => setOpen(false));
}
document.querySelectorAll(".folder-field").forEach(setupFolderField);
