function doGet() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName("SyncData") || ss.insertSheet("SyncData");
  var val = sheet.getRange("A1").getValue() || "{}";
  return ContentService.createTextOutput(val).setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName("SyncData") || ss.insertSheet("SyncData");
  sheet.getRange("A1").setValue(e.postData.contents);
  return ContentService.createTextOutput(JSON.stringify({ ok: true })).setMimeType(ContentService.MimeType.JSON);
}

// 每日 15:30–16:00 設定觸發條件執行此函式，寄送彩色 HTML 盤後戰報與持股健檢日報
function sendDailyStockReport() {
  var tz = "Asia/Taipei";
  var todayStr = Utilities.formatDate(new Date(), tz, "yyyy-MM-dd");
  var startDate = Utilities.formatDate(new Date(Date.now() - 35 * 86400000), tz, "yyyy-MM-dd");

  // 先載入 GitHub Pages top100.json（0 FinMind 額度，也可作為開盤與股價備援）
  var top100 = fetchTop100Json_();
  var top100Map = {};
  if (top100 && Array.isArray(top100.items)) {
    top100.items.forEach(function (it) {
      if (it.code) top100Map[String(it.code).trim().toUpperCase()] = it;
    });
  }

  // 1. 檢查今日是否開盤（優先 FinMind，若遇共用 IP 限流 403 則改用 top100.json / Yahoo Finance 備援）
  if (!isMarketOpenToday_(todayStr, top100)) {
    Logger.log("今日休市或尚未收盤，略過寄信：" + todayStr);
    return;
  }

  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName("SyncData");
  if (!sheet) return;
  var raw = sheet.getRange("A1").getValue();
  if (!raw) return;
  var sync = JSON.parse(raw);
  var portfolio = sync.portfolio || [];
  var watchlist = sync.watchlist || [];

  // 2. 抓中文股名對照表、加權指數、全市場三大法人
  var nameMap = fetchStockNameMap_(top100Map);
  var taiex = fetchLatestClose_("TAIEX", startDate, top100Map);
  var marketChips = fetchLatestMarketChips_(startDate);

  var textLines = [];
  textLines.push("【台股盤後戰報與持股日報】日期：" + todayStr);
  if (taiex) {
    var tSign = taiex.chg >= 0 ? "+" : "";
    textLines.push("市加權 (TAIEX)：" + fmtNum_(taiex.close) + " (" + tSign + taiex.chg + ")");
  }
  if (marketChips) {
    textLines.push(
      "全市場三大法人 (" + marketChips.date + ")：外資 " + fmtSigned_(marketChips.foreign) +
      " 億｜投信 " + fmtSigned_(marketChips.trust) +
      " 億｜自營商 " + fmtSigned_(marketChips.dealer) +
      " 億｜合計 " + fmtSigned_(marketChips.total) + " 億"
    );
  }
  textLines.push("");

  // 3. 計算持股明細與集中度
  var pfRows = [];
  var totalCost = 0;
  var totalVal = 0;
  var totalNetPnl = 0;

  portfolio.forEach(function (h) {
    var code = String(h.code || "").trim().toUpperCase();
    if (!code) return;
    var info = fetchLatestClose_(code, startDate, top100Map);
    var curr = info ? info.close : Number(h.avgCost);
    var shares = Number(h.shares || 0);
    var avgCost = Number(h.avgCost || 0);
    var cost = shares * avgCost;
    var val = shares * curr;
    var etfMode = code.indexOf("00") === 0;
    var taxRate = etfMode ? 0.001 : 0.003;
    var netPnl = Math.round(val - cost - Math.floor(val * 0.001425) - Math.floor(val * taxRate));
    var roi = cost > 0 ? (netPnl / cost) * 100 : 0;

    totalCost += cost;
    totalVal += val;
    totalNetPnl += netPnl;

    var statusLabel = "站穩續抱";
    var statusColor = "#1d4ed8";
    var statusBg = "#eff6ff";
    if (etfMode) {
      if (info && info.ma20 && curr <= info.ma20 * 1.01) {
        statusLabel = "進入加碼觀察區";
        statusColor = "#047857";
        statusBg = "#ecfdf5";
      } else {
        statusLabel = "ETF 長期續抱";
        statusColor = "#047857";
        statusBg = "#ecfdf5";
      }
    } else if (info) {
      var targetSell = Number(Math.max(info.high20 * 1.02, curr * 1.07).toFixed(1));
      var stopLoss = Number((info.low10 * 0.95).toFixed(1));
      if (curr <= stopLoss) {
        statusLabel = "跌破防守價";
        statusColor = "#b91c1c";
        statusBg = "#fef2f2";
      } else if (curr >= targetSell * 0.97) {
        statusLabel = "接近停利 (<3%)";
        statusColor = "#047857";
        statusBg = "#ecfdf5";
      } else if (info.ma20 && curr < info.ma20) {
        statusLabel = "跌破月線警戒";
        statusColor = "#b45309";
        statusBg = "#fffbeb";
      }
    }

    var stockName = nameMap[code] || "";
    pfRows.push({
      code: code,
      name: stockName,
      shares: shares,
      avgCost: avgCost,
      curr: curr,
      val: val,
      netPnl: netPnl,
      roi: roi,
      statusLabel: statusLabel,
      statusColor: statusColor,
      statusBg: statusBg
    });
  });

  var concentrationMsg = "";
  if (pfRows.length >= 2 && totalVal > 0) {
    var topItem = pfRows[0];
    pfRows.forEach(function (r) {
      if (r.val > topItem.val) topItem = r;
    });
    var topPct = (topItem.val / totalVal) * 100;
    if (topPct > 40) {
      concentrationMsg = "⚠️ 集中度提醒：" + topItem.code + " " + topItem.name + " 佔總持股 " + topPct.toFixed(1) + "%（>40%），留意單一標的波動風險。";
    }
  }

  textLines.push("■ 我的持股摘要：");
  if (pfRows.length === 0) {
    textLines.push("  （尚未建立持股）");
  } else {
    if (concentrationMsg) textLines.push("  " + concentrationMsg);
    pfRows.forEach(function (r) {
      textLines.push(
        "  • " + r.code + " " + r.name + " (" + r.shares + "股) 均價 " + r.avgCost +
        " → 現價 " + r.curr + "｜淨損益 " + fmtSignedInt_(r.netPnl) + " 元 (" + fmtSigned_(r.roi) + "%) [" + r.statusLabel + "]"
      );
    });
    var totalRoi = totalCost > 0 ? (totalNetPnl / totalCost) * 100 : 0;
    textLines.push("  ▶ 總市值約 " + fmtNum_(Math.round(totalVal)) + " 元｜總投入 " + fmtNum_(Math.round(totalCost)) + " 元｜總淨損益 " + fmtSignedInt_(Math.round(totalNetPnl)) + " 元 (" + fmtSigned_(totalRoi) + "%)");
  }

  // 4. 自選股重點觀察
  var wlRows = [];
  textLines.push("");
  textLines.push("■ 自選股重點觀察：");
  watchlist.slice(0, 12).forEach(function (rawCode) {
    var code = String(rawCode || "").trim().toUpperCase();
    if (!code) return;
    var info = fetchLatestClose_(code, startDate, top100Map);
    if (info) {
      var nearSupport = info.low10 > 0 && info.close <= info.low10 * 1.02;
      var sName = nameMap[code] || "";
      wlRows.push({
        code: code,
        name: sName,
        close: info.close,
        chg: info.chg,
        nearSupport: nearSupport
      });
      var note = nearSupport ? " [接近10日支撐區]" : "";
      textLines.push("  • " + code + " " + sName + " 收盤 " + info.close + " 元 (" + fmtSigned_(info.chg) + ")" + note);
    }
  });

  // 5. Top 100 盤後戰報摘要
  var focusList = [];
  var buyCount = 0;
  var watchCount = 0;
  var skipCount = 0;
  if (top100 && Array.isArray(top100.items) && top100.items.length > 0) {
    top100.items.forEach(function (it) {
      var hasWarn = it.volSignal && String(it.volSignal).indexOf("⚠️") !== -1;
      if (it.score >= 80 && !hasWarn) {
        buyCount++;
        focusList.push(it);
      } else if (it.score >= 60) {
        watchCount++;
        focusList.push(it);
      } else {
        skipCount++;
      }
    });
    focusList.sort(function (a, b) { return b.score - a.score; });
    focusList = focusList.slice(0, 6);

    textLines.push("");
    textLines.push("■ Top 100 盤後戰報焦點（BUY " + buyCount + " / WATCH " + watchCount + " / SKIP " + skipCount + "）：");
    focusList.forEach(function (it) {
      var plan = it.etfMode ? ("逢低區 " + it.safeBuyLow + "~" + it.safeBuyHigh) : ("損 " + it.stopLoss + " / 標 " + it.targetSell);
      textLines.push("  • " + it.code + " " + it.name + " (" + it.score + "分)｜" + it.price + " → " + plan + "｜" + (it.reasonText || ""));
    });
  }

  // 5.5 AI 盤後總教練與持股點評（若指令碼屬性有設定 GEMINI_API_KEY 則每日執行 1 次）
  var aiSummary = fetchGeminiDailySummary_({
    todayStr: todayStr,
    taiex: taiex,
    marketChips: marketChips,
    top100: top100,
    focusList: focusList,
    pfRows: pfRows,
    totalVal: totalVal
  });
  if (aiSummary) {
    textLines.push("");
    textLines.push("■ ✨ AI 盤後總教練與持股點評：");
    textLines.push("  " + aiSummary.replace(/\n/g, "\n  "));
  }

  // 6. 組裝手機友善彩色 HTML 信件
  var htmlBody = buildHtmlReport_({
    aiSummary: aiSummary,
    todayStr: todayStr,
    taiex: taiex,
    marketChips: marketChips,
    top100: top100,
    buyCount: buyCount,
    watchCount: watchCount,
    skipCount: skipCount,
    focusList: focusList,
    pfRows: pfRows,
    totalCost: totalCost,
    totalVal: totalVal,
    totalNetPnl: totalNetPnl,
    concentrationMsg: concentrationMsg,
    wlRows: wlRows
  });

  var subjectTaiex = taiex ? ("｜加權 " + fmtNum_(taiex.close) + " (" + fmtSigned_(taiex.chg) + ")") : "";
  var recipient = Session.getEffectiveUser().getEmail();
  MailApp.sendEmail({
    to: recipient,
    subject: "📈 台股盤後日報 (" + todayStr + ")" + subjectTaiex,
    body: textLines.join("\n"),
    htmlBody: htmlBody
  });
}

function isMarketOpenToday_(todayStr, top100) {
  // 1) 優先嘗試 FinMind 2330 今日資料
  try {
    var checkUrl = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=2330&start_date=" + todayStr;
    var res = UrlFetchApp.fetch(checkUrl, { muteHttpExceptions: true });
    if (res.getResponseCode() === 200) {
      var checkJson = JSON.parse(res.getContentText());
      if (checkJson.data && checkJson.data.length > 0) return true;
      return false;
    }
    Logger.log("FinMind 檢查開盤狀態回應非 200 (" + res.getResponseCode() + ")，改用備援來源");
  } catch (e) {
    Logger.log("FinMind 檢查異常，改用備援來源：" + e);
  }

  // 2) 備援 A：檢查 top100.json 最新交易日是否為今日
  if (top100 && Array.isArray(top100.items) && top100.items.length > 0) {
    var lastDate = String(top100.items[0].lastDate || "").slice(0, 10);
    if (lastDate === todayStr) return true;
  }

  // 3) 備援 B：Yahoo Finance 2330.TW 最新交易日
  try {
    var yUrl = "https://query1.finance.yahoo.com/v8/finance/chart/2330.TW?range=5d&interval=1d";
    var yRes = UrlFetchApp.fetch(yUrl, { muteHttpExceptions: true });
    if (yRes.getResponseCode() === 200) {
      var yJson = JSON.parse(yRes.getContentText());
      var result = yJson.chart && yJson.chart.result && yJson.chart.result[0];
      var tsList = result && result.timestamp;
      if (tsList && tsList.length > 0) {
        var latestTs = tsList[tsList.length - 1] * 1000;
        var latestDay = Utilities.formatDate(new Date(latestTs), "Asia/Taipei", "yyyy-MM-dd");
        return latestDay === todayStr;
      }
    }
  } catch (e) {}

  return false;
}

function buildHtmlReport_(ctx) {
  var h = [];
  h.push('<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',\'Noto Sans TC\',sans-serif;background:#f1f5f9;padding:16px;color:#0f172a;">');
  h.push('<div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:16px;overflow:hidden;border:1px solid #e2e8f0;">');

  // Header
  h.push('<div style="background:#0f172a;color:#ffffff;padding:18px 20px;">');
  h.push('<div style="font-size:12px;color:#94a3b8;">台股盤後復盤 &amp; 明日策略助手</div>');
  h.push('<div style="font-size:18px;font-weight:700;margin-top:4px;">📈 台股盤後重點日報 · ' + esc_(ctx.todayStr) + '</div>');
  h.push('</div>');

  h.push('<div style="padding:18px 20px;">');

  // Market & Institutional Summary
  if (ctx.taiex || ctx.marketChips) {
    h.push('<table style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:0 -8px 14px -8px;"><tr>');
    if (ctx.taiex) {
      var tColor = ctx.taiex.chg >= 0 ? "#dc2626" : "#059669";
      h.push('<td style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:12px;width:50%;vertical-align:top;">');
      h.push('<div style="font-size:11px;color:#64748b;font-weight:600;">市加權指數 (TAIEX)</div>');
      h.push('<div style="font-size:18px;font-weight:700;margin-top:4px;">' + fmtNum_(ctx.taiex.close) + '</div>');
      h.push('<div style="font-size:12px;font-weight:700;color:' + tColor + ';margin-top:2px;">' + fmtSigned_(ctx.taiex.chg) + '</div>');
      h.push('</td>');
    }
    if (ctx.marketChips) {
      var cColor = ctx.marketChips.total >= 0 ? "#dc2626" : "#059669";
      h.push('<td style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:12px;width:50%;vertical-align:top;">');
      h.push('<div style="font-size:11px;color:#64748b;font-weight:600;">三大法人合計 (' + esc_(ctx.marketChips.date.slice(5)) + ')</div>');
      h.push('<div style="font-size:18px;font-weight:700;color:' + cColor + ';margin-top:4px;">' + fmtSigned_(ctx.marketChips.total) + ' 億</div>');
      h.push('<div style="font-size:11px;color:#475569;margin-top:2px;">外 ' + fmtSigned_(ctx.marketChips.foreign) + ' · 投 ' + fmtSigned_(ctx.marketChips.trust) + ' · 自 ' + fmtSigned_(ctx.marketChips.dealer) + '</div>');
      h.push('</td>');
    }
    h.push('</tr></table>');
  }

  // AI Coach Card
  if (ctx.aiSummary) {
    h.push('<div style="background:#eef2ff;border:1px solid #c7d2fe;border-radius:12px;padding:12px 14px;margin-bottom:16px;">');
    h.push('<div style="font-size:12px;font-weight:700;color:#3730a3;margin-bottom:4px;">✨ AI 盤後總教練與持股點評</div>');
    h.push('<div style="font-size:12px;color:#1e293b;line-height:1.6;">' + esc_(ctx.aiSummary).replace(/\n/g, '<br>') + '</div>');
    h.push('</div>');
  }

  // Top 100 Brief
  if (ctx.focusList && ctx.focusList.length > 0) {
    h.push('<div style="margin-bottom:18px;">');
    h.push('<div style="font-size:14px;font-weight:700;margin-bottom:6px;">🔥 Top 100 盤後焦點（<span style="color:#dc2626;">BUY ' + ctx.buyCount + '</span> / <span style="color:#b45309;">WATCH ' + ctx.watchCount + '</span> / SKIP ' + ctx.skipCount + '）</div>');
    if (ctx.top100 && ctx.top100.breadth) {
      var br = ctx.top100.breadth;
      h.push('<div style="font-size:12px;color:#475569;background:#f8fafc;border-radius:8px;padding:8px 10px;margin-bottom:8px;">市場廣度：均漲 ' + fmtSigned_(br.avgChgPct) + '% ｜ ' + br.upCount + '/' + br.total + ' 檔收紅 ｜ ' + br.aboveMa20Count + '/' + br.total + ' 檔站上月線</div>');
    }
    h.push('<table style="width:100%;border-collapse:collapse;font-size:12px;">');
    ctx.focusList.forEach(function (it) {
      var isBuy = it.score >= 80 && !(it.volSignal && String(it.volSignal).indexOf("⚠️") !== -1);
      var tagBg = isBuy ? "#fee2e2" : "#fef3c7";
      var tagCol = isBuy ? "#b91c1c" : "#92400e";
      var tagTxt = isBuy ? "BUY" : "WATCH";
      var plan = it.etfMode ? ("加碼區 " + it.safeBuyLow + "~" + it.safeBuyHigh) : ("損 " + it.stopLoss + " / 標 " + it.targetSell);
      h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
      h.push('<td style="padding:7px 4px;"><span style="background:' + tagBg + ';color:' + tagCol + ';padding:2px 6px;border-radius:6px;font-size:10px;font-weight:700;">' + tagTxt + '</span> <b>' + esc_(it.code + " " + it.name) + '</b> <span style="color:#64748b;">(' + it.score + '分)</span></td>');
      h.push('<td style="padding:7px 4px;text-align:right;white-space:nowrap;"><b>' + it.price + '</b> <span style="color:#64748b;font-size:11px;">' + esc_(plan) + '</span></td>');
      h.push('</tr>');
    });
    h.push('</table></div>');
  }

  // Portfolio Section
  h.push('<div style="margin-bottom:18px;">');
  h.push('<div style="font-size:14px;font-weight:700;margin-bottom:6px;">💼 我的持股健檢</div>');
  if (ctx.concentrationMsg) {
    h.push('<div style="font-size:12px;background:#fffbeb;border:1px solid #fde68a;color:#92400e;border-radius:8px;padding:8px 10px;margin-bottom:8px;">' + esc_(ctx.concentrationMsg) + '</div>');
  }
  if (ctx.pfRows.length === 0) {
    h.push('<div style="font-size:12px;color:#64748b;">（尚未建立持股）</div>');
  } else {
    h.push('<table style="width:100%;border-collapse:collapse;font-size:12px;">');
    ctx.pfRows.forEach(function (r) {
      var pnlColor = r.netPnl >= 0 ? "#dc2626" : "#059669";
      h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
      h.push('<td style="padding:8px 4px;"><b>' + esc_(r.code + " " + r.name) + '</b> <span style="background:' + r.statusBg + ';color:' + r.statusColor + ';padding:2px 6px;border-radius:999px;font-size:10px;font-weight:700;">' + esc_(r.statusLabel) + '</span><br><span style="color:#64748b;font-size:11px;">' + fmtNum_(r.shares) + ' 股 · 均 ' + r.avgCost + ' → 現 ' + r.curr + '</span></td>');
      h.push('<td style="padding:8px 4px;text-align:right;font-weight:700;color:' + pnlColor + ';white-space:nowrap;">' + fmtSignedInt_(r.netPnl) + ' 元<br><span style="font-size:11px;">' + fmtSigned_(r.roi) + '%</span></td>');
      h.push('</tr>');
    });
    h.push('</table>');
    var totalRoi = ctx.totalCost > 0 ? (ctx.totalNetPnl / ctx.totalCost) * 100 : 0;
    var totColor = ctx.totalNetPnl >= 0 ? "#dc2626" : "#059669";
    h.push('<div style="margin-top:8px;background:#f8fafc;border-radius:10px;padding:10px 12px;font-size:12px;">總市值 <b>' + fmtNum_(Math.round(ctx.totalVal)) + ' 元</b>（投入 ' + fmtNum_(Math.round(ctx.totalCost)) + ' 元）｜ 預估淨損益 <b style="color:' + totColor + ';">' + fmtSignedInt_(Math.round(ctx.totalNetPnl)) + ' 元 (' + fmtSigned_(totalRoi) + '%)</b></div>');
  }
  h.push('</div>');

  // Watchlist Section
  if (ctx.wlRows.length > 0) {
    h.push('<div style="margin-bottom:16px;">');
    h.push('<div style="font-size:14px;font-weight:700;margin-bottom:6px;">⭐ 自選股重點觀察</div>');
    h.push('<table style="width:100%;border-collapse:collapse;font-size:12px;">');
    ctx.wlRows.forEach(function (w) {
      var chgCol = w.chg >= 0 ? "#dc2626" : "#059669";
      var supTag = w.nearSupport ? ' <span style="background:#ecfdf5;color:#047857;padding:1px 6px;border-radius:6px;font-size:10px;font-weight:700;">接近10日支撐</span>' : '';
      h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
      h.push('<td style="padding:6px 4px;"><b>' + esc_(w.code + " " + w.name) + '</b>' + supTag + '</td>');
      h.push('<td style="padding:6px 4px;text-align:right;white-space:nowrap;"><b>' + w.close + ' 元</b> <span style="color:' + chgCol + ';font-weight:600;">(' + fmtSigned_(w.chg) + ')</span></td>');
      h.push('</tr>');
    });
    h.push('</table></div>');
  }

  // CTA Footer
  h.push('<div style="text-align:center;padding-top:8px;border-top:1px solid #f1f5f9;">');
  h.push('<a href="https://qw181112.github.io/tw-stock/" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-size:12px;font-weight:700;padding:10px 18px;border-radius:10px;">開啟台股盤後復盤助手 →</a>');
  h.push('<div style="font-size:11px;color:#94a3b8;margin-top:8px;">僅供盤後研究與策略試算參考，非投資建議。</div>');
  h.push('</div>');

  h.push('</div></div></div>');
  return h.join("");
}

function fetchStockNameMap_(top100Map) {
  var map = {};
  if (top100Map) {
    Object.keys(top100Map).forEach(function (c) {
      if (top100Map[c] && top100Map[c].name) map[c] = top100Map[c].name;
    });
  }
  try {
    var res = UrlFetchApp.fetch("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo", { muteHttpExceptions: true });
    if (res.getResponseCode() === 200) {
      var json = JSON.parse(res.getContentText());
      (json.data || []).forEach(function (r) {
        if (r.stock_id && r.stock_name && !map[r.stock_id]) {
          map[String(r.stock_id).trim()] = String(r.stock_name).trim();
        }
      });
    }
  } catch (e) {}
  return map;
}

function fetchLatestMarketChips_(startDate) {
  try {
    var url = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalInstitutionalInvestors&start_date=" + startDate;
    var res = UrlFetchApp.fetch(url, { muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) return null;
    var json = JSON.parse(res.getContentText());
    var byDate = {};
    (json.data || []).forEach(function (r) {
      if (!r.date) return;
      if (!byDate[r.date]) byDate[r.date] = { foreign: 0, trust: 0, dealer: 0 };
      var netBillion = (Number(r.buy || 0) - Number(r.sell || 0)) / 1e8;
      if (r.name && r.name.indexOf("Foreign") !== -1) byDate[r.date].foreign += netBillion;
      else if (r.name && r.name.indexOf("Investment_Trust") !== -1) byDate[r.date].trust += netBillion;
      else if (r.name && r.name.indexOf("Dealer") !== -1) byDate[r.date].dealer += netBillion;
    });
    var dates = Object.keys(byDate).sort();
    if (dates.length === 0) return null;
    var lastDate = dates[dates.length - 1];
    var d = byDate[lastDate];
    var f = Number(d.foreign.toFixed(2));
    var t = Number(d.trust.toFixed(2));
    var dl = Number(d.dealer.toFixed(2));
    return {
      date: lastDate,
      foreign: f,
      trust: t,
      dealer: dl,
      total: Number((f + t + dl).toFixed(2))
    };
  } catch (e) {
    return null;
  }
}

function fetchTop100Json_() {
  try {
    var url = "https://qw181112.github.io/tw-stock/top100.json?t=" + Date.now();
    var res = UrlFetchApp.fetch(url, { muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) return null;
    return JSON.parse(res.getContentText());
  } catch (e) {
    return null;
  }
}

function fetchLatestClose_(code, startDate, top100Map) {
  // 1) 若 top100.json 已有該檔，可直接使用零額度資料
  if (top100Map && top100Map[code]) {
    var it = top100Map[code];
    var price = Number(it.price || 0);
    var chgPct = Number(it.chgPct || 0);
    var prevPrice = chgPct !== -100 ? price / (1 + chgPct / 100) : price;
    if (price > 0) {
      return {
        close: price,
        chg: Number((price - prevPrice).toFixed(2)),
        low10: Number(it.safeBuyLow || price * 0.95),
        high20: Number(it.targetSell ? it.targetSell / 1.02 : price * 1.05),
        ma20: it.aboveMa20 ? price * 0.99 : price * 1.01
      };
    }
  }

  // 2) 嘗試 FinMind
  try {
    var url = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=" + encodeURIComponent(code) + "&start_date=" + startDate;
    var res = UrlFetchApp.fetch(url, { muteHttpExceptions: true });
    if (res.getResponseCode() === 200) {
      var json = JSON.parse(res.getContentText());
      var rows = (json.data || []).filter(function (r) { return Number(r.close) > 0; });
      if (rows.length > 0) {
        rows.sort(function (a, b) { return a.date.localeCompare(b.date); });
        var last = rows[rows.length - 1];
        var prev = rows.length >= 2 ? rows[rows.length - 2] : last;
        var closes = rows.map(function (r) { return Number(r.close); });
        return buildStatsFromCloses_(closes, Number(last.close), Number(prev.close));
      }
    }
  } catch (e) {}

  // 3) 備援：Yahoo Finance (^TWII / .TW / .TWO)
  var symbols = code === "TAIEX" ? ["^TWII"] : [code + ".TW", code + ".TWO"];
  for (var i = 0; i < symbols.length; i++) {
    try {
      var yUrl = "https://query1.finance.yahoo.com/v8/finance/chart/" + encodeURIComponent(symbols[i]) + "?range=2mo&interval=1d";
      var yRes = UrlFetchApp.fetch(yUrl, { muteHttpExceptions: true });
      if (yRes.getResponseCode() !== 200) continue;
      var yJson = JSON.parse(yRes.getContentText());
      var result = yJson.chart && yJson.chart.result && yJson.chart.result[0];
      var quote = result && result.indicators && result.indicators.quote && result.indicators.quote[0];
      if (!quote || !Array.isArray(quote.close)) continue;
      var yCloses = quote.close.filter(function (c) { return typeof c === "number" && c > 0; }).map(function (c) { return Number(c.toFixed(2)); });
      if (yCloses.length > 0) {
        var lastC = yCloses[yCloses.length - 1];
        var prevC = yCloses.length >= 2 ? yCloses[yCloses.length - 2] : lastC;
        return buildStatsFromCloses_(yCloses, lastC, prevC);
      }
    } catch (e) {}
  }

  return null;
}

function buildStatsFromCloses_(closes, lastClose, prevClose) {
  var lows10 = closes.slice(-10);
  var highs20 = closes.slice(-20);
  var ma20 = null;
  if (closes.length >= 20) {
    var sum = 0;
    for (var i = closes.length - 20; i < closes.length; i++) sum += closes[i];
    ma20 = Number((sum / 20).toFixed(2));
  }
  return {
    close: lastClose,
    chg: Number((lastClose - prevClose).toFixed(2)),
    low10: Math.min.apply(null, lows10),
    high20: Math.max.apply(null, highs20),
    ma20: ma20
  };
}

function fmtNum_(n) {
  return Number(n || 0).toLocaleString("en-US");
}

function fmtSigned_(n) {
  var v = Number(n || 0);
  return (v > 0 ? "+" : "") + v.toFixed(2);
}

function fmtSignedInt_(n) {
  var v = Math.round(Number(n || 0));
  return (v > 0 ? "+" : "") + fmtNum_(v);
}

function esc_(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}


function fetchGeminiDailySummary_(ctx) {
  var props = PropertiesService.getScriptProperties();
  var apiKey = props.getProperty("GEMINI_API_KEY");
  if (!apiKey) return "";

  var customModel = props.getProperty("GEMINI_MODEL");
  var detectedModel = props.getProperty("GEMINI_DETECTED_MODEL");
  var queue = [];
  if (customModel) queue.push(customModel);
  if (detectedModel) queue.push(detectedModel);
  ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"].forEach(function (m) {
    if (queue.indexOf(m) === -1) queue.push(m);
  });

  var taiexStr = ctx.taiex ? ("加權" + ctx.taiex.close + "(" + fmtSigned_(ctx.taiex.chg) + ")") : "";
  var chipStr = ctx.marketChips ? ("三大法人合計" + fmtSigned_(ctx.marketChips.total) + "億(外資" + fmtSigned_(ctx.marketChips.foreign) + "/投信" + fmtSigned_(ctx.marketChips.trust) + ")") : "";
  var brStr = (ctx.top100 && ctx.top100.breadth && ctx.top100.breadth.total > 0) ? ("市場寬度僅" + Math.round((ctx.top100.breadth.aboveMa20Count / ctx.top100.breadth.total) * 100) + "%個股(" + ctx.top100.breadth.aboveMa20Count + "/" + ctx.top100.breadth.total + "檔)站上20MA月線") : "";
  var pfStr = ctx.pfRows.slice(0, 6).map(function (r) {
    return r.code + r.name + "(" + fmtSigned_(r.roi) + "%)";
  }).join("、");

  var prompt = "你是資深台股盤後總教練，請用繁體中文（台灣慣用語、禁止簡體或錯字）寫精簡 4 句話（約160~190字，非投資建議）。禁止只重複報數字，務必點出因果意義：前2句分析今日外資與市場寬度反映的強弱結構及明日開盤觀察重點；後2句點評目前持股的集中度風險與應對節奏。\n數據(" + ctx.todayStr + ")：" + taiexStr + "、" + chipStr + "、" + brStr + "；持股：" + (pfStr || "尚無");

  var saw404 = false;
  for (var i = 0; i < queue.length; i++) {
    var r = callGeminiGsOnce_(queue[i], apiKey, prompt);
    if (r.text) return r.text;
    if (r.status === 400 || r.status === 403) return "";
    if (r.status === 404) saw404 = true;
  }

  if (saw404) {
    var nextModel = detectLatestGeminiModelGs_(apiKey);
    if (nextModel) {
      props.setProperty("GEMINI_DETECTED_MODEL", nextModel);
      var r2 = callGeminiGsOnce_(nextModel, apiKey, prompt);
      if (r2.text) return r2.text;
    }
  }
  return "";
}

function callGeminiGsOnce_(model, apiKey, promptText) {
  try {
    var url = "https://generativelanguage.googleapis.com/v1beta/models/" + encodeURIComponent(model) + ":generateContent?key=" + encodeURIComponent(apiKey);
    var res = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      muteHttpExceptions: true,
      payload: JSON.stringify({
        contents: [{ parts: [{ text: promptText }] }],
        generationConfig: { maxOutputTokens: 2048 }
      })
    });
    var code = res.getResponseCode();
    if (code !== 200) return { status: code, text: "" };
    var json = JSON.parse(res.getContentText());
    var parts = json.candidates && json.candidates[0] && json.candidates[0].content && json.candidates[0].content.parts;
    var txt = parts ? parts.map(function (p) { return p.text || ""; }).join("").trim() : "";
    return { status: 200, text: txt };
  } catch (e) {
    return { status: 0, text: "" };
  }
}

function detectLatestGeminiModelGs_(apiKey) {
  try {
    var res = UrlFetchApp.fetch("https://generativelanguage.googleapis.com/v1beta/models?key=" + encodeURIComponent(apiKey), { muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) return null;
    var json = JSON.parse(res.getContentText());
    var excluded = ["embedding", "imagen", "veo", "tts", "audio", "image", "live"];
    var list = (json.models || []).filter(function (m) {
      var id = String(m.name || "").replace(/^models\//, "");
      var lower = id.toLowerCase();
      var methods = m.supportedGenerationMethods || [];
      if (methods.indexOf("generateContent") === -1 || lower.indexOf("gemini") !== 0) return false;
      for (var j = 0; j < excluded.length; j++) {
        if (lower.indexOf(excluded[j]) !== -1) return false;
      }
      return true;
    }).map(function (m) { return String(m.name || "").replace(/^models\//, ""); });
    if (list.length === 0) return null;
    var rank = function (id) {
      var l = id.toLowerCase();
      if (l.indexOf("hydrogen") !== -1) return 0;
      if (l.indexOf("flash") !== -1 && l.indexOf("lite") === -1) return 1;
      if (l.indexOf("lite") !== -1) return 2;
      return 3;
    };
    list.sort(function (a, b) { return rank(a) - rank(b) || b.localeCompare(a); });
    return list[0];
  } catch (e) {
    return null;
  }
}