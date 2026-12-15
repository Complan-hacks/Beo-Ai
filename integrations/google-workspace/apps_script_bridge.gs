/**
 * BEO Google Workspace Apps Script Bridge (Gmail, Calendar, Drive, Docs, Sheets).
 *
 * Deployment:
 * 1. Open https://script.google.com -> New project -> Paste this file.
 * 2. Optional security: Project Settings -> Script Properties -> add `BEO_BRIDGE_TOKEN`.
 * 3. Deploy -> New deployment -> Web app (Execute as: Me, Who has access: Anyone).
 * 4. Copy the `/exec` URL into `.env` as `APPS_SCRIPT_URL=...`.
 */

function doPost(e) {
  try {
    var body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    var expectedToken = PropertiesService.getScriptProperties().getProperty("BEO_BRIDGE_TOKEN");
    if (expectedToken && body.token !== expectedToken) {
      return jsonOut({ status: "error", error: "Unauthorized bearer token" });
    }

    var action = body.action || "";
    var params = body.params || {};
    var handlers = {
      test: function() { return { ok: true, ts: new Date().toISOString() }; },
      gmail_list_unread: gmailListUnread,
      gmail_search: gmailSearch,
      gmail_send: gmailSend,
      gmail_create_draft: gmailCreateDraft,
      calendar_get_events: calendarGetEvents,
      calendar_create_event: calendarCreateEvent,
      drive_list_files: driveListFiles,
      drive_read_doc: docsReadText,
      drive_create_doc: docsCreate,
      sheets_read: sheetsRead,
      sheets_append: sheetsAppend
    };

    if (!handlers[action]) {
      return jsonOut({ status: "error", error: "Unsupported action: " + action });
    }
    return jsonOut({ status: "success", action: action, data: handlers[action](params) });
  } catch (err) {
    return jsonOut({ status: "error", error: String(err) });
  }
}

function jsonOut(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function gmailListUnread(p) {
  var max = Number(p.limit || p.max_results || 10);
  var threads = GmailApp.search("is:unread", 0, max);
  return threads.map(function(t) {
    var m = t.getMessages()[0];
    return {
      threadId: t.getId(),
      subject: m.getSubject(),
      from: m.getFrom(),
      date: m.getDate().toISOString(),
      snippet: m.getPlainBody().slice(0, 160)
    };
  });
}

function gmailSearch(p) {
  var q = String(p.query || "in:inbox");
  var threads = GmailApp.search(q, 0, Number(p.limit || 10));
  return threads.map(function(t) {
    var m = t.getMessages()[0];
    return { threadId: t.getId(), subject: m.getSubject(), from: m.getFrom(), snippet: m.getPlainBody().slice(0, 160) };
  });
}

function gmailCreateDraft(p) {
  var d = GmailApp.createDraft(p.to, p.subject || "", p.body || "");
  return { draftId: d.getId(), to: p.to, subject: p.subject };
}

function gmailSend(p) {
  GmailApp.sendEmail(p.to, p.subject || "", p.body || "");
  return { sent: true, to: p.to };
}

function calendarGetEvents(p) {
  var now = new Date();
  var start = p.time_min ? new Date(p.time_min) : now;
  var end = p.time_max ? new Date(p.time_max) : new Date(now.getTime() + 86400000);
  var events = CalendarApp.getDefaultCalendar().getEvents(start, end);
  return events.map(function(ev) {
    return { title: ev.getTitle(), start: ev.getStartTime().toISOString(), end: ev.getEndTime().toISOString(), location: ev.getLocation() };
  });
}

function calendarCreateEvent(p) {
  var ev = CalendarApp.getDefaultCalendar().createEvent(p.title || "Beo Event", new Date(p.start), new Date(p.end));
  return { id: ev.getId(), title: ev.getTitle() };
}

function driveListFiles(p) {
  var it = p.query ? DriveApp.searchFiles("title contains '" + String(p.query).replace(/'/g, "") + "'") : DriveApp.getFiles();
  var out = [];
  var max = Number(p.limit || 12);
  while (it.hasNext() && out.length < max) {
    var f = it.next();
    out.push({ id: f.getId(), name: f.getName(), mimeType: f.getMimeType(), url: f.getUrl() });
  }
  return out;
}

function docsReadText(p) {
  var doc = DocumentApp.openById(p.doc_id);
  return { id: doc.getId(), title: doc.getName(), text: doc.getBody().getText().slice(0, 8000) };
}

function docsCreate(p) {
  var doc = DocumentApp.create(p.title || "Beo Note");
  if (p.body) doc.getBody().setText(String(p.body));
  return { id: doc.getId(), url: doc.getUrl() };
}

function sheetsRead(p) {
  var ss = SpreadsheetApp.openById(p.spreadsheet_id);
  var sheet = p.sheet_name ? ss.getSheetByName(p.sheet_name) : ss.getSheets()[0];
  return { rows: sheet.getDataRange().getValues() };
}

function sheetsAppend(p) {
  var ss = SpreadsheetApp.openById(p.spreadsheet_id);
  var sheet = p.sheet_name ? ss.getSheetByName(p.sheet_name) : ss.getSheets()[0];
  sheet.appendRow(p.row || []);
  return { appended: true };
}
