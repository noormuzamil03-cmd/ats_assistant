// ATS Assistant: floating chat widget for the Frappe desk
(function () {
	const API = "ats_assistant.assistant.api.ask";
	const STT_URL = "/api/method/ats_assistant.assistant.voice.transcribe";
	const TTS_API = "ats_assistant.assistant.voice.speak";
	const MAX_KEEP = 30;
	const MAX_RECORD_SECS = 60;

	function store_key() {
		return "ats_ai_chat_" + ((window.frappe && frappe.session && frappe.session.user) || "guest");
	}
	function load() {
		try { return JSON.parse(localStorage.getItem(store_key()) || "[]"); } catch (e) { return []; }
	}
	function save(list) {
		try { localStorage.setItem(store_key(), JSON.stringify(list.slice(-MAX_KEEP))); } catch (e) { /* ignore */ }
	}
	function esc(t) {
		return String(t == null ? "" : t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
	}

	// Small, safe markdown: tables, lists, bold, code, links (only relative /app or /desk links)
	// Desk address of this ERP: "/app" (Frappe v15) or "/desk" (newer versions)
	function desk_base() {
		const first = (window.location.pathname.split("/")[1] || "").toLowerCase();
		return first === "desk" ? "/desk" : "/app";
	}
	function desk_url(href) {
		return String(href || "").replace(/^\/(app|desk)(?=\/|$)/, desk_base());
	}
	// open an ERP link inside the desk (works on /app and /desk)
	function open_link(href) {
		const m = String(href || "").match(/^\/(app|desk)\/(.+)$/);
		if (m && frappe.set_route) {
			const parts = m[2].split(/[?#]/)[0].split("/").filter(Boolean).map((x) => decodeURIComponent(x));
			try { frappe.set_route.apply(frappe, parts); return; } catch (e) { /* fall back below */ }
		}
		window.location.href = desk_url(href);
	}

	function md(text) {
		const lines = esc(text).split("\n");
		let html = "", i = 0;
		const inline = (s) => s
			.replace(/`([^`]+)`/g, "<code>$1</code>")
			.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
			.replace(/(^|[\s(])\*([^*\s][^*]*?)\*(?=[\s).,!?:;]|$)/g, "$1<i>$2</i>")
			.replace(/(^|[\s(])_([^_\s][^_]*?)_(?=[\s).,!?:;]|$)/g, "$1<i>$2</i>")
			.replace(/\[([^\]]+)\]\((\/(?![\/\\])[^)]*)\)/g, (m, label, url) =>
				'<a href="' + encodeURI(url.trim()).replace(/"/g, "%22") + '" class="ats-ai-link">' + label + "</a>");
		while (i < lines.length) {
			const line = lines[i];
			if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
				const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
				html += '<div class="ats-ai-tw"><table><thead><tr>' + cells(line).map((c) => "<th>" + c + "</th>").join("") + "</tr></thead><tbody>";
				i += 2;
				while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
					html += "<tr>" + cells(lines[i]).map((c) => "<td>" + c + "</td>").join("") + "</tr>";
					i++;
				}
				html += "</tbody></table></div>";
				continue;
			}
			if (/^\s*[-*•]\s+/.test(line)) {
				html += "<ul>";
				while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
					html += "<li>" + inline(lines[i].replace(/^\s*[-*•]\s+/, "")) + "</li>";
					i++;
				}
				html += "</ul>";
				continue;
			}
			if (/^\s*\d+[.)]\s+/.test(line)) {
				html += "<ol>";
				while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
					html += "<li>" + inline(lines[i].replace(/^\s*\d+[.)]\s+/, "")) + "</li>";
					i++;
				}
				html += "</ol>";
				continue;
			}
			if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { i++; continue; } // "---" lines
			const h = line.match(/^\s*#{1,4}\s+(.*)$/);
			html += h ? "<p><b>" + inline(h[1]) + "</b></p>" : (line.trim() ? "<p>" + inline(line) + "</p>" : "");
			i++;
		}
		return html;
	}

	const ROLE = "AI Assistant User";

	function allowed() {
		if (!window.frappe || !frappe.session) return false;
		if (frappe.session.user === "Administrator") return true;
		return (frappe.user_roles || []).includes(ROLE);
	}

	const ICON = {
		chat: '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 01-11.6 7.1L4 21l1.9-5.4A8 8 0 1121 12z"/><path d="M8.5 11h.01M12 11h.01M15.5 11h.01"/></svg>',
		send: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z"/></svg>',
		mic: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0014 0M12 17v5M8 22h8"/></svg>',
		stop: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
		on: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 010 7M19 5a10 10 0 010 14"/></svg>',
		off: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M22 9l-6 6M16 9l6 6"/></svg>',
		play: '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><path d="M7 4v16l13-8z"/></svg>',
	};

	function pref(key, value) {
		const k = "ats_ai_" + key + "_" + ((frappe.session && frappe.session.user) || "guest");
		try {
			if (value === undefined) return localStorage.getItem(k);
			localStorage.setItem(k, value);
		} catch (e) { /* ignore */ }
		return value;
	}

	function server_error(data, fallback) {
		try {
			if (data && data._server_messages) {
				const msgs = JSON.parse(data._server_messages).map((m) => {
					try { return JSON.parse(m).message; } catch (e) { return m; }
				});
				if (msgs.length) return $("<div>").html(msgs.join(" ")).text();
			}
			if (data && data.exception) return String(data.exception).split(":").slice(-1)[0].trim();
		} catch (e) { /* ignore */ }
		return fallback;
	}

	// ---------------------------------------------------------------- voice output
	const Speaker = {
		audio: null,
		button: null,
		stop() {
			this.token = (this.token || 0) + 1; // pieces still loading will not start
			if (this.audio) { this.audio.pause(); this.audio = null; }
			if (window.speechSynthesis) window.speechSynthesis.cancel();
			if (this.button) { this.button.classList.remove("playing"); this.button.innerHTML = ICON.play + " Listen"; }
			this.button = null;
		},
		browser_voice(text, lang) {
			if (!window.speechSynthesis || !text) return false;
			const voices = window.speechSynthesis.getVoices();
			const pick = (re) => voices.find((v) => re.test(v.lang));
			let voice;
			if (/^en/i.test(lang || "")) voice = pick(/^en-(US|GB)/i) || pick(/^en/i); // English answer
			else if (/[\u0600-\u06FF]/.test(text)) voice = pick(/^ur/i); // Urdu script: only an Urdu voice
			else if (/[\u0900-\u097F]/.test(text)) voice = pick(/^hi/i); // Devanagari: Hindi voice sounds like Urdu
			else voice = pick(/^ur/i) || pick(/^hi/i) || pick(/^en-(IN|PK)/i) || pick(/^en/i); // Roman Urdu
			if (!voice) return false;
			const u = new SpeechSynthesisUtterance(text.replace(/[*_`#|>]/g, " "));
			u.voice = voice;
			u.lang = voice.lang;
			u.rate = 0.95 * (parseFloat(pref("tts_speed")) || 1);
			u.onend = () => this.stop();
			window.speechSynthesis.speak(u);
			return true;
		},
		fallback(d, text) {
			if (!this.warned) {
				this.warned = true;
				frappe.show_alert({ message: "Server voice is not available, using the browser voice.", indicator: "orange" }, 6);
			}
			return this.browser_voice(d.spoken_all || d.spoken, d.lang) || this.browser_voice(text, d.lang);
		},
		// piece by piece: the first short piece plays at once, the next one is fetched while it plays
		fetch_part(text, voice, part) {
			const key = voice + "|" + part + "|" + text;
			this.cache = this.cache || {};
			if (!this.cache[key]) {
				this.cache[key] = new Promise((resolve) => {
					frappe.call({
						method: TTS_API, args: { text: text, voice: voice, part: part }, freeze: false,
						callback: (r) => resolve(r.message || {}), error: () => resolve({ failed: 1 }),
					});
				});
				this.cache[key].then((d) => { if (!d || d.failed || !d.audio) delete this.cache[key]; });
			}
			return this.cache[key];
		},
		prefetch(text) {
			if (text) this.fetch_part(text, pref("tts_voice") || "", 0);
		},
		play(text, button, voice, speed) {
			this.stop();
			this.button = button || null;
			const token = (this.token = (this.token || 0) + 1);
			if (button) { button.classList.add("playing"); button.innerHTML = ICON.stop + " Loading…"; }
			const rate = parseFloat(speed || pref("tts_speed")) || 1;
			voice = voice || pref("tts_voice") || "";
			const alive = () => this.token === token && this.button === (button || null);
			const play_part = (part) => {
				this.fetch_part(text, voice, part).then((d) => {
					if (!alive()) return;
					if (part === 0 && button) button.innerHTML = ICON.stop + " Stop";
					if (!d || d.failed || (!d.audio && part === 0)) {
						if (!this.fallback(d || {}, text)) {
							this.stop();
							frappe.show_alert({ message: "This browser cannot play the voice.", indicator: "orange" });
						}
						return;
					}
					if (!d.audio) { this.stop(); return; }
					if (d.parts > part + 1) this.fetch_part(text, voice, part + 1); // get the next piece now
					this.audio = new Audio(d.audio);
					this.audio.playbackRate = rate;
					this.audio.onended = () => {
						if (!alive()) return;
						if (d.parts > part + 1) play_part(part + 1);
						else this.stop();
					};
					this.audio.play().catch(() => { if (!this.fallback(d, text)) this.stop(); });
				});
			};
			play_part(0);
		},
	};
	if (window.speechSynthesis) window.speechSynthesis.getVoices();

	// ---------------------------------------------------------------- voice input
	const Recorder = {
		rec: null,
		chunks: [],
		timer: null,
		started: 0,
		supported() {
			return !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
		},
		mime() {
			const types = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
			return types.find((t) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t)) || "";
		},
		async start(onTick, onDone, onError) {
			try {
				const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
				const mime = this.mime();
				this.rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
				this.chunks = [];
				this.rec.ondataavailable = (e) => { if (e.data && e.data.size) this.chunks.push(e.data); };
				this.rec.onstop = () => {
					stream.getTracks().forEach((t) => t.stop());
					clearInterval(this.timer);
					const type = (this.rec && this.rec.mimeType) || mime || "audio/webm";
					const blob = new Blob(this.chunks, { type: type });
					this.rec = null;
					onDone(blob, type);
				};
				this.rec.start();
				this.started = Date.now();
				this.timer = setInterval(() => {
					const secs = Math.round((Date.now() - this.started) / 1000);
					onTick(secs);
					if (secs >= MAX_RECORD_SECS) this.stop();
				}, 500);
			} catch (e) {
				onError(e);
			}
		},
		stop() { if (this.rec && this.rec.state !== "inactive") this.rec.stop(); },
		active() { return !!this.rec; },
	};

	function upload_audio(blob, type) {
		const ext = /ogg/.test(type) ? "ogg" : /mp4/.test(type) ? "m4a" : "webm";
		const fd = new FormData();
		fd.append("audio", blob, "voice." + ext);
		return fetch(STT_URL, {
			method: "POST",
			body: fd,
			credentials: "same-origin",
			headers: { "X-Frappe-CSRF-Token": frappe.csrf_token || "", Accept: "application/json" },
		}).then((r) => r.json().then((d) => {
			if (!r.ok || d.exc_type || d.exception) throw new Error(server_error(d, "Could not convert your voice to text."));
			return ((d.message || {}).text || "").trim();
		}));
	}

	function mic_help() {
		frappe.msgprint({
			title: "Microphone is blocked on this page",
			indicator: "orange",
			message:
				"Browsers allow the microphone only on <b>https</b> pages. Do one of these:<br><br>" +
				"<b>1.</b> In Chrome open <code>chrome://flags/#unsafely-treat-insecure-origin-as-secure</code>, " +
				"enter <code>" + frappe.utils.escape_html(window.location.origin) + "</code>, " +
				"set it to <b>Enabled</b> and click <b>Relaunch</b>.<br>" +
				"<b>2.</b> Or run the ERP on https (SSL).<br><br>" +
				"Then tap the mic button and click <b>Allow</b>.",
		});
	}

	// ---------------------------------------------------------------- tables: chart + Excel
	const EXPORT_URL = "/api/method/ats_assistant.assistant.api.export_table";
	const DS_EXPORT_URL = "/api/method/ats_assistant.assistant.api.export_dataset";
	const DS_API = "ats_assistant.assistant.api.get_dataset";

	function num(v) {
		const t = String(v == null ? "" : v).replace(/[,\s%]|rs\.?|pkr/gi, "");
		return t !== "" && !isNaN(t) ? parseFloat(t) : null;
	}

	function download_excel(heads, rows, title) {
		post_download(EXPORT_URL, { data: JSON.stringify([heads].concat(rows)), title: title || "ATS Assistant" }, title);
	}

	// Excel of the COMPLETE list behind an answer (all rows, not only those shown in the chat)
	function download_dataset(ds) {
		if (!ds.id) return download_excel(ds.columns, ds.rows, ds.title);
		post_download(DS_EXPORT_URL, { id: ds.id, title: ds.title || "ATS Assistant" }, ds.title);
	}

	function post_download(url, fields, title) {
		const fd = new FormData();
		Object.keys(fields).forEach((k) => fd.append(k, fields[k]));
		frappe.show_alert({ message: "Preparing Excel…", indicator: "blue" }, 3);
		fetch(url, {
			method: "POST",
			body: fd,
			credentials: "same-origin",
			headers: { "X-Frappe-CSRF-Token": frappe.csrf_token || "" },
		})
			.then((r) => { if (!r.ok) throw new Error(r.status); return r.blob(); })
			.then((blob) => {
				const a = document.createElement("a");
				a.href = URL.createObjectURL(blob);
				a.download = String(title || "ats_assistant").replace(/[^a-z0-9]+/gi, "_").toLowerCase() + "_" + frappe.datetime.now_date() + ".xlsx";
				document.body.appendChild(a);
				a.click();
				setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
			})
			.catch(() => frappe.show_alert({ message: "Excel download failed (the list may have expired - ask again).", indicator: "red" }));
	}

	const COLORS = ["#d23a2e", "#2f6fdf", "#1f9d55", "#f59e0b", "#8b5cf6", "#0ea5e9", "#ec4899", "#64748b", "#14b8a6", "#a16207"];
	const TOTAL_ROW = /^\s*(total|grand total|kul|sum|overall|total active employees)\b/i;

	function chart_rows(rows) {
		// leave out "Total" rows, and "IT - ATS" -> "IT" when all labels share the company suffix
		rows = rows.filter((r) => !TOTAL_ROW.test(String(r[0])));
		const suffix = rows.length ? (String(rows[0][0]).match(/ - [^-]+$/) || [""])[0] : "";
		if (suffix && rows.every((r) => String(r[0]).endsWith(suffix))) {
			rows = rows.map((r) => [String(r[0]).slice(0, -suffix.length)].concat(r.slice(1)));
		}
		return rows;
	}

	function numeric_columns(heads, rows) {
		return heads.map((h, i) => i).filter((i) =>
			i > 0 && rows.filter((r) => num(r[i]) !== null).length >= Math.max(1, Math.ceil(rows.length * 0.8)));
	}

	function bar_chart(heads, rows, col) {
		const top = rows.slice().sort((a, b) => (num(b[col]) || 0) - (num(a[col]) || 0)).slice(0, 25);
		const max = Math.max.apply(null, top.map((r) => Math.max(0, num(r[col]) || 0)).concat([1]));
		let html = "";
		top.forEach((r, i) => {
			const v = Math.max(0, num(r[col]) || 0);
			html += '<div class="ats-ai-bar-row"><span class="lbl" title="' + esc(r[0]) + '">' + esc(r[0]) + "</span>" +
				'<span class="bar"><i style="width:' + Math.max(1, Math.round((v / max) * 100)) + "%;background:" +
				COLORS[i % COLORS.length] + '"></i></span><span class="val">' + esc(r[col]) + "</span></div>";
		});
		if (rows.length > top.length) html += '<div class="ats-ai-chart-note">Top ' + top.length + " of " + rows.length + "</div>";
		return html;
	}

	function pie_chart(heads, rows, col) {
		const vals = rows.map((r) => Math.max(0, num(r[col]) || 0));
		const total = vals.reduce((a, b) => a + b, 0) || 1;
		const R = 42, C = 2 * Math.PI * R;
		let offset = 0, arcs = "", legend = "";
		vals.forEach((v, i) => {
			const len = (v / total) * C;
			const color = COLORS[i % COLORS.length];
			arcs += '<circle r="' + R + '" cx="60" cy="60" fill="none" stroke="' + color + '" stroke-width="22" ' +
				'stroke-dasharray="' + len.toFixed(2) + " " + (C - len).toFixed(2) + '" stroke-dashoffset="' + (-offset).toFixed(2) + '"></circle>';
			offset += len;
			legend += '<div class="lg"><i style="background:' + color + '"></i><span class="lbl">' + esc(rows[i][0]) +
				'</span><b>' + esc(rows[i][col]) + "</b><em>" + Math.round((v / total) * 100) + "%</em></div>";
		});
		return '<div class="ats-ai-pie"><svg viewBox="0 0 120 120" width="120" height="120"><g transform="rotate(-90 60 60)">' +
			arcs + '</g><text x="60" y="64" text-anchor="middle" class="ttl">' + esc(String(Math.round(total * 100) / 100)) +
			'</text></svg><div class="legend">' + legend + "</div></div>";
	}

	// Chart box with Bar / Pie switch and a column picker
	function chart_box(heads, rows, auto) {
		rows = chart_rows(rows);
		const cols = numeric_columns(heads, rows);
		if (!cols.length || rows.length < 2) return null;
		const box = document.createElement("div");
		box.className = "ats-ai-chart";
		let col = cols[0];
		let type = rows.length <= 6 && cols.length === 1 ? "pie" : "bar";
		const draw = () => {
			let head = '<div class="ats-ai-chart-head"><span class="ats-ai-chart-title">' + esc(heads[col]) + "</span>";
			head += '<span class="sw"><button data-t="bar" class="' + (type === "bar" ? "on" : "") + '">Bar</button>' +
				'<button data-t="pie" class="' + (type === "pie" ? "on" : "") + '">Pie</button></span>';
			if (cols.length > 1) {
				head += '<select>' + cols.map((i) => '<option value="' + i + '"' + (i === col ? " selected" : "") + ">" +
					esc(heads[i]) + "</option>").join("") + "</select>";
			}
			box.innerHTML = head + "</div>" + (type === "pie" ? pie_chart(heads, rows, col) : bar_chart(heads, rows, col));
			box.querySelectorAll(".sw button").forEach((b) => b.addEventListener("click", () => { type = b.dataset.t; draw(); }));
			const sel = box.querySelector("select");
			if (sel) sel.addEventListener("change", () => { col = parseInt(sel.value, 10); draw(); });
		};
		draw();
		box.style.display = auto ? "block" : "none";
		return box;
	}

	function table_rows(table) {
		const heads = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent.trim());
		const rows = Array.from(table.querySelectorAll("tbody tr")).map((tr) =>
			Array.from(tr.children).map((td) => td.textContent.trim()));
		return { heads: heads, rows: rows };
	}

	// the complete list (dataset) a chat table was taken from, if it has more rows than the table
	function dataset_for(t, datasets) {
		if (!datasets || !datasets.length || !t.rows.length) return null;
		const norm = (v) => String(v == null ? "" : v).replace(/,/g, "").trim().toLowerCase();
		const probe = t.rows.slice(0, 3).map((r) => norm(r[0])).filter((x) => x);
		let best = null;
		datasets.forEach((ds) => {
			if (!ds || !ds.rows || ds.total <= t.rows.length) return;
			const cells = new Set();
			ds.rows.slice(0, 500).forEach((r) => r.forEach((c) => cells.add(norm(c))));
			const hits = probe.filter((x) => cells.has(x) || cells.has(x.replace(/ - [a-z]+$/, ""))).length;
			if (hits && hits >= Math.min(2, probe.length) && (!best || ds.total > best.total)) best = ds;
		});
		return best;
	}

	function enhance_tables(container, auto_chart, datasets) {
		container.querySelectorAll(".ats-ai-tw").forEach((wrap) => {
			const table = wrap.querySelector("table");
			if (!table || wrap.dataset.tools) return;
			wrap.dataset.tools = "1";
			const t = table_rows(table);
			if (!t.rows.length) return;
			const bar = document.createElement("div");
			bar.className = "ats-ai-tools";
			const chart = chart_box(t.heads, t.rows, auto_chart);
			if (chart) {
				const btn = document.createElement("button");
				btn.textContent = "📊 Chart";
				btn.addEventListener("click", () => { chart.style.display = chart.style.display === "none" ? "block" : "none"; });
				bar.appendChild(btn);
			}
			const full = dataset_for(t, datasets);
			const xl = document.createElement("button");
			xl.textContent = full ? "⬇ Excel (all " + full.total + ")" : "⬇ Excel";
			xl.title = full ? "Complete list with all " + full.total + " rows" : "";
			xl.addEventListener("click", () => full ? download_dataset(full) : download_excel(t.heads, t.rows));
			bar.appendChild(xl);
			if (full) {
				const va = document.createElement("button");
				va.textContent = "View all " + full.total;
				va.addEventListener("click", () => show_dataset(full));
				bar.appendChild(va);
			}
			wrap.after(bar);
			if (chart) bar.after(chart);
		});
	}

	// Full data behind the answer: "View all" opens a big window with search, column filters, sorting,
	// paging, totals, column picker, chart, copy, print and Excel (always the COMPLETE list)
	function load_full(ds, cb) {
		if (ds.full || !ds.id || ds.rows.length >= ds.total) return cb(ds);
		frappe.call({
			method: DS_API, args: { id: ds.id }, freeze: true, freeze_message: "Loading all " + ds.total + " rows…",
			callback: (r) => {
				const m = r.message || {};
				if (m.rows) { ds.rows = m.rows; ds.full = 1; ds.link_col = m.link_col; ds.doctype = m.doctype; }
				cb(ds);
			},
			error: () => cb(ds),
		});
	}

	function show_dataset(ds) {
		load_full(ds, (ds) => open_dataset(ds));
	}

	function open_dataset(ds) {
		const d = new frappe.ui.Dialog({ title: ds.title, size: "extra-large" });
		const root = d.$body[0];
		root.innerHTML =
			'<div class="ats-ai-ds">' +
			'<div class="ats-ai-ds-bar"><input type="search" class="q" placeholder="Search all columns…">' +
			'<span class="cnt"></span>' +
			'<div class="cols-wrap"><button class="btn btn-xs btn-default cols">Columns ▾</button><div class="cols-menu"></div></div>' +
			'<button class="btn btn-xs btn-default clr" title="Clear search and filters">Clear</button>' +
			'<button class="btn btn-xs btn-default ch">📊 Chart</button>' +
			'<button class="btn btn-xs btn-default cp" title="Copy for Excel / WhatsApp">Copy</button>' +
			'<button class="btn btn-xs btn-default pr">Print</button>' +
			'<button class="btn btn-xs btn-primary xl">⬇ Excel</button></div>' +
			(ds.rows.length < ds.total ? '<div class="ats-ai-ds-warn">Only ' + ds.rows.length + " of " + ds.total +
				" rows could be loaded (the list may have expired). Ask the question again for the complete list.</div>" : "") +
			'<div class="ats-ai-ds-chart"></div><div class="ats-ai-ds-table"></div>' +
			'<div class="ats-ai-ds-pager"><button class="btn btn-xs btn-default prev">‹ Prev</button><span class="pg"></span>' +
			'<button class="btn btn-xs btn-default next">Next ›</button><select class="ps"><option>50</option>' +
			'<option selected>100</option><option>250</option><option>500</option></select><span>rows per page</span></div></div>';
		const cols = ds.columns;
		const numeric = cols.map((c, i) => {
			const vals = ds.rows.slice(0, 300).map((r) => r[i]).filter((v) => v !== null && v !== "" && v !== undefined);
			return vals.length > 0 && vals.filter((v) => num(v) !== null).length >= vals.length * 0.9;
		});
		const shown = cols.map(() => true);
		const filters = cols.map(() => "");
		let sort = { col: -1, asc: true };
		let page = 0;
		let size = 100;
		const box = root.querySelector(".ats-ai-ds-table");
		const cnt = root.querySelector(".cnt");
		const search = root.querySelector(".q");
		const fmt = (v, i) => {
			if (v === null || v === undefined) return "";
			if (numeric[i] && typeof v === "number") return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
			return String(v);
		};
		const slug = (dt) => String(dt || "").toLowerCase().replace(/ /g, "-");
		const match = (v, f, i) => {
			if (!f) return true;
			const m = numeric[i] && f.match(/^\s*(>=|<=|>|<|=)\s*(-?[\d.,]+)\s*$/);
			if (m) {
				const x = num(v), y = num(m[2]);
				if (x === null) return false;
				return m[1] === ">" ? x > y : m[1] === "<" ? x < y : m[1] === ">=" ? x >= y : m[1] === "<=" ? x <= y : x === y;
			}
			return String(v == null ? "" : v).toLowerCase().includes(f.toLowerCase());
		};
		const visible = () => {
			const q = search.value.trim().toLowerCase();
			let list = ds.rows.filter((r) =>
				(!q || r.some((c) => String(c == null ? "" : c).toLowerCase().includes(q))) &&
				filters.every((f, i) => match(r[i], f, i)));
			if (sort.col >= 0) {
				const i = sort.col;
				list = list.slice().sort((a, b) => {
					const x = num(a[i]), y = num(b[i]);
					const c = x !== null && y !== null ? x - y
						: String(a[i] == null ? "" : a[i]).localeCompare(String(b[i] == null ? "" : b[i]), undefined, { numeric: true });
					return sort.asc ? c : -c;
				});
			}
			return list;
		};
		const idx = () => cols.map((c, i) => i).filter((i) => shown[i]);
		const paint_head = () => {
			const ix = idx();
			let html = '<table><thead><tr><th class="rn">#</th>' + ix.map((i) => '<th data-i="' + i + '" class="' +
				(numeric[i] ? "n" : "") + '">' + esc(cols[i]) + (sort.col === i ? (sort.asc ? " ▲" : " ▼") : "") + "</th>").join("") +
				'</tr><tr class="flt"><th></th>' + ix.map((i) => '<th><input data-i="' + i + '" value="' + esc(filters[i]) +
				'" placeholder="' + (numeric[i] ? "e.g. >100" : "filter") + '"></th>').join("") + "</tr></thead><tbody></tbody><tfoot></tfoot></table>";
			box.innerHTML = html;
			box.querySelectorAll("thead tr:first-child th[data-i]").forEach((th) => th.addEventListener("click", () => {
				const i = parseInt(th.dataset.i, 10);
				sort = { col: i, asc: sort.col === i ? !sort.asc : true };
				paint_head();
				paint_body();
			}));
			box.querySelectorAll(".flt input").forEach((inp) => inp.addEventListener("input", () => {
				filters[parseInt(inp.dataset.i, 10)] = inp.value;
				page = 0;
				paint_body();
			}));
		};
		const paint_body = () => {
			const list = visible();
			const ix = idx();
			const pages = Math.max(1, Math.ceil(list.length / size));
			if (page >= pages) page = pages - 1;
			const from = page * size;
			let html = "";
			list.slice(from, from + size).forEach((r, k) => {
				html += '<tr><td class="rn">' + (from + k + 1) + "</td>" + ix.map((i) => {
					let cell = esc(fmt(r[i], i));
					if (ds.doctype && ds.link_col === i && r[i]) {
						cell = '<a href="' + desk_base() + "/" + slug(ds.doctype) + "/" + encodeURIComponent(r[i]) + '" target="_blank">' + cell + "</a>";
					}
					return '<td class="' + (numeric[i] ? "n" : "") + '">' + cell + "</td>";
				}).join("") + "</tr>";
			});
			box.querySelector("tbody").innerHTML = html || '<tr><td colspan="' + (ix.length + 1) + '" class="none">No rows match.</td></tr>';
			// totals of the filtered rows for number columns
			const tot = ix.map((i) => {
				if (!numeric[i] || i === 0) return "<td></td>";
				const sum = list.reduce((a, r) => a + (num(r[i]) || 0), 0);
				return '<td class="n">' + sum.toLocaleString(undefined, { maximumFractionDigits: 2 }) + "</td>";
			});
			box.querySelector("tfoot").innerHTML = ix.some((i) => numeric[i] && i !== 0)
				? '<tr><td class="rn">Σ</td>' + tot.join("") + "</tr>" : "";
			cnt.textContent = list.length === ds.rows.length ? ds.rows.length + " rows" : list.length + " of " + ds.rows.length + " rows";
			root.querySelector(".pg").textContent = "Page " + (page + 1) + " of " + pages;
			root.querySelector(".prev").disabled = page === 0;
			root.querySelector(".next").disabled = page >= pages - 1;
			root.querySelector(".xl").textContent = "⬇ Excel (" + list.length + ")";
		};
		const cols_menu = root.querySelector(".cols-menu");
		cols_menu.innerHTML = cols.map((c, i) => '<label><input type="checkbox" data-i="' + i + '" checked> ' + esc(c) + "</label>").join("");
		root.querySelector(".cols").addEventListener("click", () => cols_menu.classList.toggle("open"));
		cols_menu.querySelectorAll("input").forEach((cb) => cb.addEventListener("change", () => {
			shown[parseInt(cb.dataset.i, 10)] = cb.checked;
			if (!shown.some((x) => x)) { shown[0] = true; cols_menu.querySelector("input").checked = true; }
			paint_head();
			paint_body();
		}));
		search.addEventListener("input", () => { page = 0; paint_body(); });
		root.querySelector(".clr").addEventListener("click", () => {
			search.value = "";
			filters.fill("");
			sort = { col: -1, asc: true };
			page = 0;
			paint_head();
			paint_body();
		});
		root.querySelector(".prev").addEventListener("click", () => { page--; paint_body(); box.scrollTop = 0; });
		root.querySelector(".next").addEventListener("click", () => { page++; paint_body(); box.scrollTop = 0; });
		root.querySelector(".ps").addEventListener("change", (e) => { size = parseInt(e.target.value, 10); page = 0; paint_body(); });
		const export_rows = () => {
			const ix = idx();
			return { heads: ix.map((i) => cols[i]), rows: visible().map((r) => ix.map((i) => r[i])) };
		};
		root.querySelector(".xl").addEventListener("click", () => {
			const e = export_rows();
			const filtered = e.rows.length !== ds.rows.length || e.heads.length !== cols.length || sort.col >= 0;
			if (!filtered && ds.id && ds.rows.length >= ds.total) download_dataset(ds);
			else download_excel(e.heads, e.rows, ds.title);
		});
		root.querySelector(".cp").addEventListener("click", () => {
			const e = export_rows();
			const tsv = [e.heads].concat(e.rows).map((r) => r.map((c) => String(c == null ? "" : c).replace(/\t|\n/g, " ")).join("\t")).join("\n");
			frappe.utils.copy_to_clipboard ? frappe.utils.copy_to_clipboard(tsv) : navigator.clipboard.writeText(tsv);
			frappe.show_alert({ message: "Copied " + e.rows.length + " rows - paste into Excel.", indicator: "green" }, 4);
		});
		root.querySelector(".pr").addEventListener("click", () => {
			const e = export_rows();
			const w = window.open("", "_blank");
			const head = "<tr><th>#</th>" + e.heads.map((h) => "<th>" + esc(h) + "</th>").join("") + "</tr>";
			const body = e.rows.map((r, k) => "<tr><td>" + (k + 1) + "</td>" + r.map((c) => "<td>" + esc(c == null ? "" : c) + "</td>").join("") + "</tr>").join("");
			w.document.write("<!DOCTYPE html><html><head><meta charset='utf-8'><title>" + esc(ds.title) + "</title><style>" +
				"@page{size:A4 landscape;margin:10mm}body{font-family:Arial,sans-serif;font-size:10px}h3{margin:0 0 6px}" +
				"table{border-collapse:collapse;width:100%}th,td{border:1px solid #bbb;padding:3px 5px;text-align:left}" +
				"th{background:#eee}thead{display:table-header-group}tr{break-inside:avoid}</style></head><body><h3>" + esc(ds.title) +
				"</h3><div style='margin-bottom:6px;color:#555'>" + e.rows.length + " rows · " + esc(frappe.datetime.now_datetime()) +
				"</div><table><thead>" + head + "</thead><tbody>" + body + "</tbody></table></body></html>");
			w.document.close();
			setTimeout(() => w.print(), 400);
		});
		const chart_area = root.querySelector(".ats-ai-ds-chart");
		const ch = root.querySelector(".ch");
		if (!chart_box(cols, ds.rows.slice(0, 50), true)) ch.style.display = "none";
		ch.addEventListener("click", () => {
			if (chart_area.firstChild) { chart_area.innerHTML = ""; return; }
			const c = chart_box(cols, visible().slice(0, 50), true);
			if (c) chart_area.appendChild(c);
		});
		paint_head();
		paint_body();
		d.show();
	}

	function dataset_strip(datasets) {
		const wrap = document.createElement("div");
		wrap.className = "ats-ai-datasets";
		(datasets || []).forEach((ds) => {
			if (!ds || !ds.rows || !ds.rows.length) return;
			const row = document.createElement("div");
			row.className = "ats-ai-ds-row";
			row.innerHTML = '<span title="' + esc(ds.title) + '">📋 ' + esc(ds.title) + " · " + ds.total + " rows</span>";
			const view = document.createElement("button");
			view.textContent = "View all";
			view.addEventListener("click", () => show_dataset(ds));
			const xl = document.createElement("button");
			xl.textContent = "⬇ Excel (all)";
			xl.title = "All " + ds.total + " rows";
			xl.addEventListener("click", () => download_dataset(ds));
			row.appendChild(view);
			row.appendChild(xl);
			wrap.appendChild(row);
		});
		return wrap.children.length ? wrap : null;
	}

	// ---------------------------------------------------------------- page context
	// What the user has open (a record, a list or a report), so "iski attendance" needs no ID.
	const muted = {};
	const OWN_DOCTYPES = ["ATS AI Log", "ATS AI Automation", "ATS AI Glossary"]; // never a topic of a question
	function route_key() {
		try { return (frappe.get_route() || []).join("/"); } catch (e) { return ""; }
	}
	function page_context() {
		let route = [];
		try { route = frappe.get_route() || []; } catch (e) { return null; }
		if (muted[route.join("/")]) return null;
		try {
			if (route[0] === "Form" && window.cur_frm && cur_frm.doctype === route[1] && cur_frm.doc
				&& !cur_frm.is_new() && !OWN_DOCTYPES.includes(cur_frm.doctype)) {
				const d = cur_frm.doc;
				const tf = cur_frm.meta && cur_frm.meta.title_field;
				const title = (tf && d[tf]) || d.employee_name || d.title || d.item_name || d.customer_name
					|| d.supplier_name || d.machine_name || "";
				return { type: "form", doctype: cur_frm.doctype, name: d.name, title: String(title || "").slice(0, 140),
					label: "📄 " + __(cur_frm.doctype) + ": " + (title && title !== d.name ? title + " (" + d.name + ")" : d.name) };
			}
			if (route[0] === "List" && window.cur_list && cur_list.doctype === route[1] && !OWN_DOCTYPES.includes(cur_list.doctype)) {
				let filters = [];
				try { filters = cur_list.get_filters_for_args ? cur_list.get_filters_for_args() : cur_list.filters || []; } catch (e) { filters = []; }
				filters = (filters || []).filter((f) => Array.isArray(f)).slice(0, 10);
				return { type: "list", doctype: cur_list.doctype, filters: filters,
					label: "📋 " + __(cur_list.doctype) + " list" + (filters.length ? " (" + filters.length + " filter" + (filters.length > 1 ? "s" : "") + ")" : "") };
			}
			if (route[0] === "query-report" && frappe.query_report && frappe.query_report.report_name === route[1]) {
				let filters = {};
				try { filters = frappe.query_report.get_filter_values(false) || {}; } catch (e) { filters = {}; }
				return { type: "report", report: route[1], filters: filters, label: "📊 " + __(route[1]) };
			}
		} catch (e) {
			return null;
		}
		return null;
	}

	// ---------------------------------------------------------------- widget
	function build() {
		if (!allowed()) return;
		if (document.getElementById("ats-ai-fab")) return;
		const fab = document.createElement("button");
		fab.id = "ats-ai-fab";
		fab.title = "ATS Assistant";
		fab.innerHTML = ICON.chat;

		const panel = document.createElement("div");
		panel.id = "ats-ai-panel";
		panel.innerHTML =
			'<div class="ats-ai-head"><div><b>ATS Assistant</b><span>ERP data, reports &amp; HR</span></div>' +
			'<div><button class="ats-ai-auto" title="My automations">⏰</button><button class="ats-ai-max" title="Bigger window">⤢</button><button class="ats-ai-voice" title="Read answers aloud (on/off)"></button><button class="ats-ai-vset" title="Voice settings">⚙</button>' +
			'<button class="ats-ai-clear" title="Clear chat">Clear</button><button class="ats-ai-close" title="Close">&times;</button></div></div>' +
			'<div class="ats-ai-body"></div>' +
			'<div class="ats-ai-ctx" title="The assistant knows this page: ask e.g. &quot;iski attendance&quot;"><span></span>' +
			'<button title="Do not use this page">&times;</button></div>' +
			'<div class="ats-ai-foot">' +
			'<button class="ats-ai-mic" title="Ask by voice">' + ICON.mic + "</button>" +
			'<textarea rows="1" placeholder="Ask anything or tap the mic…"></textarea>' +
			'<button class="ats-ai-send" title="Send">' + ICON.send + "</button></div>";

		document.body.appendChild(fab);
		document.body.appendChild(panel);

		const body = panel.querySelector(".ats-ai-body");
		const input = panel.querySelector("textarea");
		const send_btn = panel.querySelector(".ats-ai-send");
		const mic_btn = panel.querySelector(".ats-ai-mic");
		const voice_btn = panel.querySelector(".ats-ai-voice");
		const placeholder = input.placeholder;
		const ctx_bar = panel.querySelector(".ats-ai-ctx");
		function paint_ctx() {
			const c = page_context();
			ctx_bar.classList.toggle("show", !!c);
			ctx_bar.querySelector("span").textContent = c ? c.label : "";
			return c;
		}
		ctx_bar.querySelector("button").addEventListener("click", () => {
			muted[route_key()] = 1;
			paint_ctx();
		});
		const repaint_ctx = () => {
			if (!panel.classList.contains("open")) return;
			[300, 1200].forEach((t) => setTimeout(paint_ctx, t));
		};
		if (frappe.router && frappe.router.on) frappe.router.on("change", repaint_ctx);
		$(document).on("form-refresh", repaint_ctx);
		let chat = load();

		// ---------------- automation results (scheduled questions / reminders)
		let inbox = [];
		const seen = new Set(chat.filter((c) => c.auto_id).map((c) => c.auto_id));
		const badge = document.createElement("span");
		badge.className = "ats-ai-badge";
		fab.appendChild(badge);
		function paint_badge() {
			badge.textContent = inbox.length > 9 ? "9+" : String(inbox.length);
			badge.style.display = inbox.length ? "flex" : "none";
		}
		function flush_inbox() {
			if (!inbox.length || !panel.classList.contains("open")) return;
			const items = inbox;
			inbox = [];
			paint_badge();
			const welcome = body.querySelector(".ats-ai-welcome");
			if (welcome) welcome.remove();
			items.forEach((d) => {
				const head = (d.kind === "Reminder" ? "⏰ **Reminder**" : "📊 **" + (d.title || "Automation") + "**") +
					(d.time ? " · " + d.time.slice(11, 16) : "");
				const content = head + "\n\n" + (d.answer || "");
				const ds = (d.datasets || []).filter((x) => x && x.rows && x.rows.length);
				chat.push({ role: "assistant", content: content, auto: 1, auto_id: d.id, datasets: ds });
				bubble("assistant", content, "automation", { datasets: ds });
			});
			save(chat);
			body.scrollTop = body.scrollHeight;
			frappe.call({ method: "ats_assistant.assistant.automation.mark_read",
				args: { ids: JSON.stringify(items.map((d) => d.id)) }, freeze: false });
		}
		function add_to_inbox(list, silent) {
			const known = new Set(inbox.map((d) => d.id));
			const fresh = (list || []).filter((d) => d && d.id && !known.has(d.id) && !seen.has(d.id));
			if (!silent && fresh.length && !panel.classList.contains("open")) {
				const d = fresh[fresh.length - 1];
				const label = (d.kind === "Reminder" ? "⏰ Reminder" : "📊 " + esc(d.title || "Automation")) +
					(fresh.length > 1 ? " (+" + (fresh.length - 1) + " more)" : "") + " is ready in the assistant";
				const a = frappe.show_alert({ message: label, indicator: d.error ? "red" : "blue" }, 10);
				if (a && a.on) a.css("cursor", "pointer").on("click", () => fab.click());
			}
			(list || []).forEach((d) => {
				if (d && d.id && !known.has(d.id) && !seen.has(d.id)) {
					seen.add(d.id);
					inbox.push(d);
				}
			});
			paint_badge();
			flush_inbox();
		}
		let next_check = null;
		function plan_check(ms) {
			if (next_check) clearTimeout(next_check);
			next_check = setTimeout(load_inbox, Math.max(3000, ms));
		}
		function load_inbox() {
			frappe.call({ method: "ats_assistant.assistant.automation.get_inbox", freeze: false,
				callback: (r) => {
					const m = r.message || {};
					add_to_inbox(Array.isArray(m) ? m : m.items || []);
					if (m.running) plan_check(5000); // a result is being prepared: look again in 5 s
					else if (m.next_in !== null && m.next_in !== undefined && m.next_in < 3600)
						plan_check((Math.max(m.next_in, 0) + 15) * 1000); // just after the next automation starts
					else plan_check(60000);
				},
				error: () => plan_check(60000) });
		}
		if (frappe.realtime && frappe.realtime.on) {
			frappe.realtime.on("ats_ai_delivery", (d) => add_to_inbox([d]));
		}
		paint_badge();
		load_inbox();
		// live (socket.io) notifications may not reach the browser: load_inbox() plans its own next check
		// (5 s while a result is being prepared, right after the next automation is due, else every minute)
		document.addEventListener("visibilitychange", () => {
			if (!document.hidden) load_inbox();
		});
		let busy = false;
		let current = {};
		// live status from the server ("Checking attendance…", "Running the report…")
		if (frappe.realtime && frappe.realtime.on) {
			frappe.realtime.on("ats_ai_progress", (d) => {
				if (d && d.rid && d.rid === current.rid) current.text = d.text;
			});
		}
		let auto_voice = pref("voice") === "1";

		function paint_voice() {
			voice_btn.innerHTML = auto_voice ? ICON.on : ICON.off;
			voice_btn.classList.toggle("on", auto_voice);
			voice_btn.title = auto_voice ? "Voice ON: every answer is read aloud" : "Voice OFF";
		}
		paint_voice();

		// 👍 / 👎 on an answer: saved in the audit log so wrong answers can be found and fixed
		function feedback_buttons(log, current) {
			const wrap = document.createElement("span");
			wrap.className = "ats-ai-fb";
			const paint = (v) => {
				wrap.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
			};
			const send = (v, note) => {
				paint(v);
				const item = chat.find((c) => c.log === log);
				if (item) { item.fb = v; save(chat); }
				frappe.call({ method: "ats_assistant.assistant.api.feedback", args: { log: log, value: v, note: note || "" },
					freeze: false, callback: () => frappe.show_alert({ message: v === "Good" ? "Thanks!" : "Thanks - this answer is marked for checking.", indicator: v === "Good" ? "green" : "orange" }, 3) });
			};
			[["Good", "👍", "Good answer"], ["Bad", "👎", "Wrong / not helpful"]].forEach(([v, icon, title]) => {
				const b = document.createElement("button");
				b.className = "ats-ai-play";
				b.dataset.v = v;
				b.title = title;
				b.textContent = icon;
				b.addEventListener("click", () => {
					if (v === "Good") return send(v);
					frappe.prompt({ fieldname: "note", fieldtype: "Small Text", label: "What was wrong? (optional)" },
						(r) => send(v, r.note), "Wrong answer", "Send");
				});
				wrap.appendChild(b);
			});
			if (current) paint(current);
			return wrap;
		}

		// Change data from the chat: the AI only makes a preview; this button (the user) runs it
		function action_box(act, item) {
			const box = document.createElement("div");
			box.className = "ats-ai-action";
			const state = (item && item.act_state) || "";
			if (state) {
				box.innerHTML = "<span class='ats-ai-act-state'>" + (state === "done" ? "✅ Kaam ho gaya - report neeche hai"
					: state === "failed" ? "⚠️ Nahi chala - neeche dekhein" : "✖ Cancel kar diya, kuch nahi badla") + "</span>";
				return box;
			}
			const ops = Object.entries(act.ops || {}).map(([k, v]) => esc(k) + ": " + v).join(" · ");
			box.innerHTML = "<div class='ats-ai-act-title'>⚠️ " + esc(act.title || "Change") + "</div>" +
				"<div class='ats-ai-act-ops'>" + ops + " · " + (act.minutes || 15) + " minute tak</div>";
			const yes = document.createElement("button");
			yes.className = "ats-ai-act-yes";
			yes.textContent = "✅ Haan, karo (" + act.count + ")";
			const no = document.createElement("button");
			no.className = "ats-ai-act-no";
			no.textContent = "Cancel";
			const mark = (st) => {
				if (item) { item.act_state = st; save(chat); }
				box.innerHTML = action_box(act, { act_state: st }).innerHTML;
			};
			yes.addEventListener("click", () => {
				yes.disabled = no.disabled = true;
				yes.textContent = "Ho raha hai…";
				frappe.call({ method: "ats_assistant.assistant.api.run_action", args: { id: act.id }, freeze: true,
					freeze_message: "Records badle ja rahe hain…",
					callback: (r) => {
						const d = r.message || {};
						mark("done");
						const ds = (d.datasets || []).filter((x) => x && x.rows && x.rows.length);
						chat.push({ role: "assistant", content: d.answer || "Done.", log: d.log,
							datasets: ds.map((x) => Object.assign({}, x, { rows: x.rows.slice(0, 100), full: 0 })) });
						save(chat);
						bubble("assistant", d.answer || "Done.", "report", { datasets: ds, log: d.log });
					},
					error: () => { mark("failed"); },
				});
			});
			no.addEventListener("click", () => {
				yes.disabled = no.disabled = true;
				frappe.call({ method: "ats_assistant.assistant.api.cancel_action", args: { id: act.id }, freeze: false,
					callback: () => mark("cancelled"), error: () => mark("cancelled") });
			});
			const row = document.createElement("div");
			row.className = "ats-ai-act-btns";
			row.appendChild(yes);
			row.appendChild(no);
			box.appendChild(row);
			return box;
		}

		function bubble(role, text, meta, opts) {
			opts = opts || {};
			const div = document.createElement("div");
			div.className = "ats-ai-msg " + (role === "user" ? "me" : "bot");
			const content = document.createElement("div");
			content.className = "ats-ai-content";
			div.appendChild(content);
			const finish = () => {
				content.innerHTML = role === "user" ? "<p>" + esc(text) + "</p>" : md(text);
				if (role !== "user") {
					enhance_tables(content, opts.chart, opts.datasets);
					const strip = dataset_strip(opts.datasets);
					if (strip) content.appendChild(strip);
					if (opts.action) content.appendChild(action_box(opts.action, opts.item));
				}
				body.scrollTop = body.scrollHeight;
				if (opts.done) opts.done();
			};
			if (opts.typing && role !== "user" && text) {
				// answer appears word by word
				const steps = Math.min(45, Math.max(6, Math.ceil(text.length / 14)));
				let i = 0;
				const tick = () => {
					i++;
					content.innerHTML = md(text.slice(0, Math.ceil((text.length * i) / steps)));
					body.scrollTop = body.scrollHeight;
					if (i < steps) setTimeout(tick, 20);
					else finish();
				};
				tick();
			} else {
				finish();
			}
			if (role !== "user" || meta) {
				const m = document.createElement("div");
				m.className = "ats-ai-meta";
				if (meta) m.appendChild(document.createTextNode(meta));
				if (role !== "user" && text) {
					const play = document.createElement("button");
					play.className = "ats-ai-play";
					play.innerHTML = ICON.play + " Listen";
					// start preparing the voice as soon as the mouse / finger reaches the button
					play.addEventListener("mouseenter", () => Speaker.prefetch(text), { once: true });
					play.addEventListener("touchstart", () => Speaker.prefetch(text), { once: true, passive: true });
					play.addEventListener("click", () => {
						if (play.classList.contains("playing")) Speaker.stop();
						else Speaker.play(text, play);
					});
					m.appendChild(play);
					const copy = document.createElement("button");
					copy.className = "ats-ai-play";
					copy.textContent = "Copy";
					copy.addEventListener("click", () => {
						const done = () => { copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1500); };
						if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done);
						else {
							const ta = document.createElement("textarea");
							ta.value = text; document.body.appendChild(ta); ta.select();
							try { document.execCommand("copy"); done(); } catch (e) { /* ignore */ }
							ta.remove();
						}
					});
					m.appendChild(copy);
					if (opts.log) m.appendChild(feedback_buttons(opts.log, opts.fb));
				}
				div.appendChild(m);
			}
			body.appendChild(div);
			body.scrollTop = body.scrollHeight;
			return div;
		}

		const SUGGESTIONS = [
			"Today's attendance", "Who is late today?", "Department-wise attendance chart",
			"How many active employees?", "Who is absent today?", "Open work orders",
		];

		function render() {
			body.innerHTML = "";
			if (!chat.length) {
				const w = document.createElement("div");
				w.className = "ats-ai-welcome";
				w.innerHTML = "<b>Hi " + esc((frappe.session.user_fullname || "").split(" ")[0] || "there") + "!</b>";
				body.appendChild(w);
			}
			chat.forEach((c) => bubble(c.role, c.content, "", { datasets: c.datasets, log: c.log, fb: c.fb, action: c.action, item: c }));
		}

		function ask(text, via_voice) {
			const q = (text || input.value).trim();
			if (!q || busy) return;
			busy = true;
			Speaker.stop();
			input.value = "";
			input.style.height = "";
			send_btn.disabled = true;
			mic_btn.disabled = true;
			// automation results are not part of the conversation (they would confuse follow-up questions)
			const history = chat.filter((c) => !c.auto).slice(-8).map((c) => ({ role: c.role, content: c.content, page: c.page || "" }));
			const welcome = body.querySelector(".ats-ai-welcome");
			if (welcome) welcome.remove();
			const ctx = paint_ctx();
			chat.push({ role: "user", content: q, page: ctx ? ctx.label.replace(/^\S+\s/, "") : "" });
			save(chat);
			bubble("user", q, (via_voice ? "🎤 " : "") + (ctx ? ctx.label : ""));
			const wait = document.createElement("div");
			wait.className = "ats-ai-msg bot ats-ai-wait";
			wait.innerHTML = "<p>…</p>";
			body.appendChild(wait);
			body.scrollTop = body.scrollHeight;
			const started = Date.now();
			const rid = Math.random().toString(36).slice(2, 12);
			current = { rid: rid, text: "Thinking" };
			const paint = () => {
				wait.innerHTML = "<p>" + esc(current.text) + "… " + Math.round((Date.now() - started) / 1000) + "s</p>";
			};
			const timer = setInterval(paint, 1000);

			frappe.call({
				method: API,
				args: {
					question: q, history: JSON.stringify(history), voice: via_voice ? 1 : 0, rid: rid,
					context: ctx ? JSON.stringify({ type: ctx.type, doctype: ctx.doctype, name: ctx.name, title: ctx.title,
						filters: ctx.filters, report: ctx.report }) : null,
				},
				freeze: false,
				callback: (r) => {
					const d = r.message || {};
					const ans = d.answer || "No answer received.";
					const datasets = d.datasets || [];
					const item = { role: "assistant", content: ans, log: d.log, action: d.action || null,
						datasets: datasets.filter((x) => x.rows && x.rows.length).map((x) =>
						Object.assign({}, x, { rows: x.rows.slice(0, 100), full: 0 })) };
					chat.push(item);
					save(chat);
					wait.remove();
					const secs = Math.round((Date.now() - started) / 1000);
					const msg = bubble("assistant", ans, secs + "s", {
						typing: true,
						chart: /chart|graph|wise|compar|bar\b|pie/i.test(q),
						datasets: datasets,
						log: d.log,
						action: d.action || null,
						item: item,
					});
					if (/automation|reminder|yaad|schedule|baad|baje|roz|daily|har /i.test(q)) load_inbox();
					if ((auto_voice || via_voice) && !d.error) {
						Speaker.play(ans, msg.querySelector(".ats-ai-play"));
					}
				},
				error: () => {
					wait.remove();
					bubble("assistant", "No response from the server. Please try again.");
				},
				always: () => {
					clearInterval(timer);
					current = {};
					busy = false;
					send_btn.disabled = false;
					mic_btn.disabled = false;
					input.focus();
				},
			});
		}

		function stop_recording_ui() {
			mic_btn.classList.remove("rec");
			mic_btn.innerHTML = ICON.mic;
			input.placeholder = placeholder;
		}

		mic_btn.addEventListener("click", () => {
			if (busy) return;
			if (Recorder.active()) { Recorder.stop(); return; }
			if (!Recorder.supported()) { mic_help(); return; }
			Speaker.stop();
			mic_btn.classList.add("rec");
			mic_btn.innerHTML = ICON.stop;
			input.placeholder = "Speak now… (tap the button again when done)";
			Recorder.start(
				(secs) => { input.placeholder = "Listening… " + secs + "s (tap to stop)"; },
				(blob, type) => {
					stop_recording_ui();
					if (blob.size < 800) return;
					input.placeholder = "Converting your voice to text…";
					mic_btn.disabled = true;
					upload_audio(blob, type)
						.then((text) => {
							input.placeholder = placeholder;
							mic_btn.disabled = false;
							if (!text) {
								frappe.show_alert({ message: "Could not understand the audio, please try again.", indicator: "orange" });
								return;
							}
							ask(text, true);
						})
						.catch((e) => {
							input.placeholder = placeholder;
							mic_btn.disabled = false;
							frappe.show_alert({ message: e.message || "Could not convert your voice to text.", indicator: "red" }, 7);
						});
				},
				(err) => {
					stop_recording_ui();
					if (err && (err.name === "NotAllowedError" || err.name === "SecurityError")) {
						frappe.show_alert({ message: "Microphone permission denied. Please allow the mic in your browser.", indicator: "red" }, 7);
					} else if (err && err.name === "NotFoundError") {
						frappe.show_alert({ message: "No microphone found on this computer.", indicator: "red" }, 7);
					} else {
						mic_help();
					}
				}
			);
		});

		panel.querySelector(".ats-ai-max").addEventListener("click", () => panel.classList.toggle("big"));
		panel.querySelector(".ats-ai-auto").addEventListener("click", () => {
			if (frappe.set_route) frappe.set_route("List", "ATS AI Automation");
			else window.location.href = desk_base() + "/ats-ai-automation";
		});

		panel.querySelector(".ats-ai-vset").addEventListener("click", () => {
			const vd = new frappe.ui.Dialog({
				title: "Voice settings",
				fields: [
					{ fieldname: "voice", label: "Voice", fieldtype: "Select", default: pref("tts_voice") || "uzma",
						options: [
							{ label: "Uzma - Urdu, female (Pakistan)", value: "uzma" },
							{ label: "Asad - Urdu, male (Pakistan)", value: "asad" },
							{ label: "Gul - Urdu, female (soft)", value: "gul" },
							{ label: "Salman - Urdu, male (deep)", value: "salman" },
							{ label: "Swara - Hindustani, female (very natural)", value: "swara" },
							{ label: "Madhur - Hindustani, male (very natural)", value: "madhur" },
						] },
					{ fieldname: "speed", label: "Speed", fieldtype: "Select", default: pref("tts_speed") || "1",
						options: [{ label: "Slow (0.85x)", value: "0.85" }, { label: "Normal", value: "1" },
							{ label: "Fast (1.15x)", value: "1.15" }, { label: "Very fast (1.3x)", value: "1.3" }] },
					{ fieldname: "auto", label: "Read every answer aloud", fieldtype: "Check", default: auto_voice ? 1 : 0 },
					{ fieldname: "hint", fieldtype: "HTML", options: '<div class="text-muted small">Tap <b>Test</b> to hear the voice. ' +
						"The voice always says the same words as the written answer; English answers use a matching English voice.</div>" },
				],
				primary_action_label: "Save",
				primary_action: (v) => {
					pref("tts_voice", v.voice);
					pref("tts_speed", v.speed);
					auto_voice = !!v.auto;
					pref("voice", auto_voice ? "1" : "0");
					paint_voice();
					vd.hide();
				},
				secondary_action_label: "Test",
				secondary_action: () => Speaker.play("Assalam o alaikum! Aaj 312 log present hain aur 18 absent hain. " +
					"Sab se zyada absent Concrete Plant mein hain.", null, vd.get_value("voice"), vd.get_value("speed")),
			});
			vd.show();
		});

		voice_btn.addEventListener("click", () => {
			auto_voice = !auto_voice;
			pref("voice", auto_voice ? "1" : "0");
			if (!auto_voice) Speaker.stop();
			paint_voice();
		});

		fab.addEventListener("click", () => {
			panel.classList.toggle("open");
			if (panel.classList.contains("open")) {
				render();
				paint_ctx();
				flush_inbox();
				load_inbox();
				input.focus();
			} else {
				Speaker.stop();
				Recorder.stop();
			}
		});
		panel.querySelector(".ats-ai-close").addEventListener("click", () => {
			panel.classList.remove("open");
			Speaker.stop();
			Recorder.stop();
		});
		panel.querySelector(".ats-ai-clear").addEventListener("click", () => {
			Speaker.stop();
			chat = [];
			save(chat);
			seen.clear();
			render();
		});
		send_btn.addEventListener("click", () => ask());
		input.addEventListener("keydown", (e) => {
			if (e.key === "Enter" && !e.shiftKey) {
				e.preventDefault();
				ask();
			}
		});
		input.addEventListener("input", () => {
			input.style.height = "";
			input.style.height = Math.min(input.scrollHeight, 120) + "px";
		});
		body.addEventListener("click", (e) => {
			const a = e.target.closest("a.ats-ai-link");
			if (!a) return;
			e.preventDefault();
			const href = a.getAttribute("href");
			if (e.ctrlKey || e.metaKey) window.open(desk_url(href), "_blank");
			else open_link(href);
		});
	}

	if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build);
	else build();
	$(document).on("app_ready", build);
})();
