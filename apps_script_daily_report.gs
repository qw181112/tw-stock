// Meridian 子午線 · Google Sheets 雙向同步（SyncData / TradeJournal）與每日盤中／盤後日報腳本
function doGet(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var target = (e && e.parameter && e.parameter.target) ? String(e.parameter.target).trim().toLowerCase() : "";
  if (target === "journal_ping") {
    return ContentService.createTextOutput(JSON.stringify({ ok: true, supportsJournal: true })).setMimeType(ContentService.MimeType.JSON);
  }
  var sheetName = (target === "journal") ? "TradeJournal" : "SyncData";
  var sheet = ss.getSheetByName(sheetName) || ss.insertSheet(sheetName);
  var val = sheet.getRange("A1").getValue() || "{}";
  return ContentService.createTextOutput(val).setMimeType(ContentService.MimeType.JSON);
}

function writeSheetWithRollingBackup_(sheet, contentStr) {
  var nowTs = Utilities.formatDate(new Date(), "Asia/Taipei", "yyyy-MM-dd HH:mm:ss");
  var nextStr = String(contentStr || "{}");
  try {
    var prevVal = String(sheet.getRange("A1").getValue() || "");
    if (prevVal && prevVal !== "{}" && prevVal !== nextStr) {
      var prevTs = String(sheet.getRange("B1").getValue() || nowTs);
      var b1Val = String(sheet.getRange("A2").getValue() || "");
      var b1Ts = String(sheet.getRange("B2").getValue() || "");
      var b2Val = String(sheet.getRange("A3").getValue() || "");
      var b2Ts = String(sheet.getRange("B3").getValue() || "");
      sheet.getRange("A2:C4").setValues([
        [prevVal, prevTs, "自動滾動備份 #1（上一版）"],
        [b1Val, b1Ts, b1Val ? "自動滾動備份 #2" : ""],
        [b2Val, b2Ts, b2Val ? "自動滾動備份 #3" : ""]
      ]);
    }
  } catch (err) {
    Logger.log("寫入滾動備份警告（不影響主資料寫入）：" + err);
  }
  sheet.getRange("A1").setValue(nextStr);
  sheet.getRange("B1").setValue(nowTs);
}

function doPost(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var target = (e && e.parameter && e.parameter.target) ? String(e.parameter.target).trim().toLowerCase() : "";
  var sheetName = (target === "journal") ? "TradeJournal" : "SyncData";
  var sheet = ss.getSheetByName(sheetName) || ss.insertSheet(sheetName);
  writeSheetWithRollingBackup_(sheet, e && e.postData ? e.postData.contents : "{}");
  return ContentService.createTextOutput(JSON.stringify({ ok: true, sheet: sheetName, rollingBackup: 3 })).setMimeType(ContentService.MimeType.JSON);
}

// 每日 17:00–18:00 設定觸發條件執行此函式，寄送彩色 HTML 盤後戰報與持股健檢日報
function sendDailyStockReport() {
  var runStartMs = Date.now();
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

  // 1. 檢查今日是否開盤（優先 top100.json，其次 FinMind / Yahoo Finance）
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

  // 2. 收集所有需要查詢的代號（去重，避免持股與自選重複抓取）
  var neededCodes = ["TAIEX"];
  var seenCode = { TAIEX: true };
  portfolio.forEach(function (h) {
    var c = String(h.code || "").trim().toUpperCase();
    if (c && !seenCode[c]) {
      seenCode[c] = true;
      neededCodes.push(c);
    }
  });
  watchlist.slice(0, 12).forEach(function (rawCode) {
    var c = String(rawCode || "").trim().toUpperCase();
    if (c && !seenCode[c]) {
      seenCode[c] = true;
      neededCodes.push(c);
    }
  });

  // 3. 並行批次抓取股價、加權與全市場三大法人（優先吃今日 top100.json，其餘用 fetchAll 並行）
  var topMarketDate = (top100 && top100.macro && top100.macro.latestMarketDate)
    ? String(top100.macro.latestMarketDate).slice(0, 10)
    : ((top100 && top100.items && top100.items[0] && top100.items[0].lastDate) ? String(top100.items[0].lastDate).slice(0, 10) : "");
  var topIsToday = Boolean(topMarketDate === todayStr);
  var staleTop100Msg = topIsToday
    ? ""
    : ("⚠️ 雲端選股更新延遲提醒：今日 top100.json 尚未完成更新，下方「Top 100 盤後焦點／強勢突破清單」為前次（" + (topMarketDate || "舊檔") + "）資料；上方您的持股與大盤指數已即時補抓今日最新收盤價。");
  var stockStatsMap = batchFetchStockCloses_(neededCodes, startDate, top100Map, top100, todayStr);
  var taiex = stockStatsMap["TAIEX"] || null;
  var marketChips = extractMarketChipsFromTop100_(top100, todayStr) || fetchLatestMarketChips_(startDate);
  var nameMap = fetchStockNameMap_(top100Map, neededCodes, portfolio);
  Logger.log("1/3 股價、籌碼與股名載入完成（耗時 " + ((Date.now() - runStartMs) / 1000).toFixed(1) + " 秒）");

  var textLines = [];
  textLines.push("【台股盤後戰報與持股日報】日期：" + todayStr);
  if (staleTop100Msg) {
    textLines.push(staleTop100Msg);
  }
  if (taiex) {
    var tSign = taiex.chg >= 0 ? "+" : "";
    textLines.push("市加權 (TAIEX)：" + fmtNum_(taiex.close) + " (" + tSign + taiex.chg + ")");
  }
  if (marketChips) {
    var dTxt = (typeof marketChips.dealerSelf === "number" && typeof marketChips.dealerHedge === "number")
      ? ("自營自行 " + fmtSigned_(marketChips.dealerSelf) + " 億｜自營避險 " + fmtSigned_(marketChips.dealerHedge))
      : ("自營商 " + fmtSigned_(marketChips.dealer));
    textLines.push(
      "全市場三大法人 (" + marketChips.date + ")：外資 " + fmtSigned_(marketChips.foreign) +
      " 億｜投信 " + fmtSigned_(marketChips.trust) +
      " 億｜" + dTxt +
      " 億｜合計 " + fmtSigned_(marketChips.total) + " 億"
    );
  }
  textLines.push("");

  // 4. 計算持股明細與集中度
  var pfRows = [];
  var totalCost = 0;
  var totalVal = 0;
  var totalNetPnl = 0;

  portfolio.forEach(function (h) {
    var code = String(h.code || "").trim().toUpperCase();
    if (!code) return;
    var info = stockStatsMap[code] || null;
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

    var priceRoi = avgCost > 0 ? ((curr - avgCost) / avgCost) * 100 : 0;
    var evalRes = evaluateHoldingHealthGs_(h, info, top100Map[code] || null, curr, priceRoi, etfMode);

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
      stratTag: evalRes.stratTag,
      guideHint: evalRes.guideHint,
      statusLabel: evalRes.statusLabel,
      statusColor: evalRes.statusColor,
      statusBg: evalRes.statusBg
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
      var hintSuffix = r.guideHint ? ("｜" + r.guideHint) : "";
      textLines.push(
        "  • [" + r.stratTag + "] " + r.code + " " + r.name + " (" + r.shares + "股) 均價 " + r.avgCost +
        " → 現價 " + r.curr + "｜淨損益 " + fmtSignedInt_(r.netPnl) + " 元 (" + fmtSigned_(r.roi) + "%) [" + r.statusLabel + "]" + hintSuffix
      );
    });
    var totalRoi = totalCost > 0 ? (totalNetPnl / totalCost) * 100 : 0;
    textLines.push("  ▶ 總市值約 " + fmtNum_(Math.round(totalVal)) + " 元｜總投入 " + fmtNum_(Math.round(totalCost)) + " 元｜總淨損益 " + fmtSignedInt_(Math.round(totalNetPnl)) + " 元 (" + fmtSigned_(totalRoi) + "%)");
  }

  // 5. 自選股重點觀察
  var wlRows = [];
  textLines.push("");
  textLines.push("■ 自選股重點觀察：");
  watchlist.slice(0, 12).forEach(function (rawCode) {
    var code = String(rawCode || "").trim().toUpperCase();
    if (!code) return;
    var info = stockStatsMap[code] || null;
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

  // 6. Top 100 盤後戰報摘要（穩健低接焦點 + 強勢突破精選）
  var focusList = [];
  var breakoutAll = [];
  var breakoutList = [];
  var breakoutCount = 0;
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
      if (it.isBreakout === true) {
        breakoutAll.push(it);
      }
    });
    focusList.sort(function (a, b) {
      var wa = a.volSignal && String(a.volSignal).indexOf("⚠️") !== -1 ? 1 : 0;
      var wb = b.volSignal && String(b.volSignal).indexOf("⚠️") !== -1 ? 1 : 0;
      return (wa - wb) || (Number(b.score || 0) - Number(a.score || 0));
    });
    focusList = focusList.slice(0, 6);

    breakoutAll.sort(function (a, b) {
      var wa = a.breakoutReasons && String(a.breakoutReasons).indexOf("⚠️") !== -1 ? 1 : 0;
      var wb = b.breakoutReasons && String(b.breakoutReasons).indexOf("⚠️") !== -1 ? 1 : 0;
      var ta = a.breakoutTier === "CANDIDATE" ? 1 : 0;
      var tb = b.breakoutTier === "CANDIDATE" ? 1 : 0;
      return (wa - wb) || (ta - tb) ||
             (Number(b.momentumScore || 0) - Number(a.momentumScore || 0)) ||
             (Number(b.volRatio || 0) - Number(a.volRatio || 0));
    });
    breakoutCount = breakoutAll.length;
    breakoutList = breakoutAll.slice(0, 6);

    textLines.push("");
    textLines.push("■ Top 100 盤後戰報焦點（BUY " + buyCount + " / WATCH " + watchCount + " / SKIP " + skipCount + "）：");
    if (Array.isArray(top100.topSubSectors) && top100.topSubSectors.length > 0) {
      var subTxt = top100.topSubSectors.map(function (s) {
        var sg = Number(s.avgChgPct || 0) >= 0 ? "+" : "";
        var ld = s.leaderCode ? (" · 領漲 " + s.leaderCode + (s.leaderName || "")) : "";
        return s.name + " (" + sg + Number(s.avgChgPct || 0).toFixed(2) + "%" + ld + ")";
      }).join(" ｜ ");
      textLines.push("  ▶ 今日強勢次族群：" + subTxt);
    }
    focusList.forEach(function (it) {
      var plan = it.etfMode ? ("逢低區 " + it.safeBuyLow + "~" + it.safeBuyHigh) : ("損 " + it.stopLoss + " / 標 " + it.targetSell);
      var evTxt = (it.isDisposition ? " [⚠️處置]" : "")
        + (it.isExDivToday ? " [📅今日除息]" : (it.recentExDiv && it.recentExDiv.date ? (" [除息" + String(it.recentExDiv.date).slice(5) + "]") : ""))
        + (it.isNoPe ? " [⚠️無PE/虧損]" : "")
        + (it.isMarginKnife ? " [⚠️融資接刀]" : "");
      textLines.push("  • " + it.code + " " + it.name + evTxt + " (" + it.score + "分)｜" + it.price + " → " + plan + "｜" + (it.reasonText || ""));
    });

    textLines.push("");
    textLines.push("■ 🚀 強勢突破精選（共 " + breakoutCount + " 檔）：");
    if (breakoutList.length === 0) {
      textLines.push("  今日無符合量價條件之突破標的");
    } else {
      breakoutList.forEach(function (it) {
        var vr = it.volRatio ? ("｜量比 " + Number(it.volRatio).toFixed(1) + "x") : "";
        var ch = typeof it.chipNet5 === "number" ? ("｜法人5日 " + fmtSignedInt_(it.chipNet5) + "張") : "";
        var bs = it.breakoutStop ? ("｜防守 " + it.breakoutStop) : "";
        var tLbl = it.breakoutTier === "CANDIDATE" ? "候補" : "突破";
        var evTxt = (it.isDisposition ? " [⚠️處置]" : "")
          + (it.isExDivToday ? " [📅今日除息]" : (it.recentExDiv && it.recentExDiv.date ? (" [除息" + String(it.recentExDiv.date).slice(5) + "]") : ""))
          + (it.isNoPe ? " [⚠️無PE/虧損]" : "")
          + (it.isMarginKnife ? " [⚠️融資接刀]" : "");
        textLines.push("  • [" + tLbl + "] " + it.code + " " + it.name + evTxt + " (" + Number(it.momentumScore || 0) + "分)｜" + it.price + vr + ch + bs);
      });
    }
  }

  // 6.5 AI 盤後總教練與持股點評（保留時間預算，避免接近 360 秒上限時影響寄信）
  var aiSummary = "";
  if (Date.now() - runStartMs < 150000) {
    aiSummary = fetchGeminiDailySummary_({
      runStartMs: runStartMs,
      todayStr: todayStr,
      taiex: taiex,
      marketChips: marketChips,
      top100: top100,
      focusList: focusList,
      breakoutAll: breakoutAll,
      breakoutCount: breakoutCount,
      breakoutList: breakoutList,
      pfRows: pfRows,
      totalVal: totalVal
    });
  } else {
    Logger.log("接近執行時間預算，略過 AI 總結以確保優先寄出日報");
  }
  if (aiSummary) {
    textLines.push("");
    textLines.push("■ ✨ AI 盤後總教練與持股點評：");
    textLines.push("  " + aiSummary.replace(/\n/g, "\n  "));
  }
  Logger.log("2/3 AI 摘要處理完成，準備寄出信件（耗時 " + ((Date.now() - runStartMs) / 1000).toFixed(1) + " 秒）");

  // 7. 組裝手機友善彩色 HTML 信件
  var htmlBody = buildHtmlReport_({
    aiSummary: aiSummary,
    todayStr: todayStr,
    topIsToday: topIsToday,
    staleTop100Msg: staleTop100Msg,
    taiex: taiex,
    marketChips: marketChips,
    top100: top100,
    buyCount: buyCount,
    watchCount: watchCount,
    skipCount: skipCount,
    focusList: focusList,
    breakoutAll: breakoutAll,
    breakoutCount: breakoutCount,
    breakoutList: breakoutList,
    pfRows: pfRows,
    totalCost: totalCost,
    totalVal: totalVal,
    totalNetPnl: totalNetPnl,
    concentrationMsg: concentrationMsg,
    wlRows: wlRows
  });

  var subjectTaiex = taiex ? ("｜加權 " + fmtNum_(taiex.close) + " (" + fmtSigned_(taiex.chg) + ")") : "";
  var staleSubjTag = topIsToday ? "" : " [⚠️選股待更新]";
  var recipient = Session.getEffectiveUser().getEmail();
  MailApp.sendEmail({
    to: recipient,
    subject: "📈 台股盤後日報 (" + todayStr + ")" + staleSubjTag + subjectTaiex,
    body: textLines.join("\n"),
    htmlBody: htmlBody
  });
  Logger.log("已寄出日報，總耗時：" + ((Date.now() - runStartMs) / 1000).toFixed(2) + " 秒");
}

function isMarketOpenToday_(todayStr, top100) {
  // 1) 優先檢查 top100.json 最新交易日是否為今日（0 秒免額度）
  if (top100 && Array.isArray(top100.items) && top100.items.length > 0) {
    var lastDate = String(top100.items[0].lastDate || "").slice(0, 10);
    if (lastDate === todayStr) return true;
  }

  // 2) 嘗試 FinMind 2330 今日資料（若為空陣列不提早結束，繼續往下走備援）
  try {
    var checkUrl = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=2330&start_date=" + todayStr;
    var res = UrlFetchApp.fetch(checkUrl, { muteHttpExceptions: true });
    if (res.getResponseCode() === 200) {
      var checkJson = JSON.parse(res.getContentText());
      if (checkJson.data && checkJson.data.length > 0) return true;
    } else {
      Logger.log("FinMind 檢查開盤狀態回應非 200 (" + res.getResponseCode() + ")，改用備援來源");
    }
  } catch (e) {
    Logger.log("FinMind 檢查異常，改用備援來源：" + e);
  }

  // 3) 備援：Yahoo Finance 2330.TW 最新交易日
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

function extractMarketChipsFromTop100_(top100, todayStr) {
  if (!top100 || !top100.macro || !top100.macro.marketChips) return null;
  var mc = top100.macro.marketChips;
  if (!Array.isArray(mc.dates) || mc.dates.length === 0) return null;
  var idx = mc.dates.length - 1;
  var lastDate = String(mc.dates[idx] || "");
  if (lastDate !== todayStr && String(top100.macro.latestMarketDate || "") !== todayStr) return null;
  var resObj = {
    date: lastDate,
    foreign: Number(mc.foreign[idx] || 0),
    trust: Number(mc.trust[idx] || 0),
    dealer: Number(mc.dealer[idx] || 0),
    total: Number(mc.total[idx] || 0)
  };
  var instD = top100.macro.instDetail;
  if (instD && Array.isArray(instD.rows)) {
    instD.rows.forEach(function (r) {
      var nm = String(r.name || "");
      if (nm.indexOf("自行買賣") !== -1) resObj.dealerSelf = Number(r.net);
      else if (nm.indexOf("避險") !== -1) resObj.dealerHedge = Number(r.net);
    });
  }
  return resObj;
}

function batchFetchStockCloses_(codes, startDate, top100Map, top100, todayStr) {
  var results = {};
  var missing = [];

  // 0) 優先從今日 top100.json 取得 TAIEX 與個股（0 額度、0 等待）
  var macroToday = Boolean(
    top100 && top100.macro && String(top100.macro.latestMarketDate || "").slice(0, 10) === todayStr
  );
  if (macroToday && typeof top100.macro.taiexClose === "number") {
    results["TAIEX"] = {
      close: Number(top100.macro.taiexClose),
      chg: Number(top100.macro.taiexSpread || 0),
      low10: Number(top100.macro.taiexClose),
      high20: Number(top100.macro.taiexClose),
      ma20: null
    };
  }

  codes.forEach(function (code) {
    if (results[code]) return;
    var it = top100Map && top100Map[code];
    if (it && String(it.lastDate || "").slice(0, 10) === todayStr) {
      var price = Number(it.price || 0);
      var chgPct = Number(it.chgPct || 0);
      var prevPrice = chgPct !== -100 ? price / (1 + chgPct / 100) : price;
      if (price > 0) {
        var hc = Array.isArray(it.historyCloses) ? it.historyCloses : [];
        var calcAvg = function (arr, n) {
          if (!arr || arr.length < n) return null;
          var s = 0;
          for (var idx = arr.length - n; idx < arr.length; idx++) s += Number(arr[idx] || 0);
          return Number((s / n).toFixed(2));
        };
        results[code] = {
          close: price,
          chg: Number((price - prevPrice).toFixed(2)),
          low10: hc.length >= 10 ? Math.min.apply(null, hc.slice(-10)) : Number(it.safeBuyLow || price * 0.95),
          high20: hc.length >= 20 ? Math.max.apply(null, hc.slice(-20)) : Number(it.targetSell ? it.targetSell / 1.02 : price * 1.05),
          ma5: typeof it.ma5 === "number" ? Number(it.ma5) : calcAvg(hc, 5),
          ma10: typeof it.ma10 === "number" ? Number(it.ma10) : calcAvg(hc, 10),
          ma20: typeof it.ma20 === "number" ? Number(it.ma20) : (calcAvg(hc, 20) || (it.aboveMa20 ? price * 0.99 : price * 1.01))
        };
        return;
      }
    }
    missing.push(code);
  });

  if (missing.length === 0) return results;

  // 1) FinMind 並行批次請求（UrlFetchApp.fetchAll）
  var fmRequests = missing.map(function (code) {
    return {
      url: "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=" + encodeURIComponent(code) + "&start_date=" + startDate,
      muteHttpExceptions: true
    };
  });
  var stillMissing = [];
  try {
    var fmResponses = UrlFetchApp.fetchAll(fmRequests);
    for (var i = 0; i < missing.length; i++) {
      var code = missing[i];
      var res = fmResponses[i];
      var parsedOk = false;
      try {
        if (res && res.getResponseCode() === 200) {
          var json = JSON.parse(res.getContentText());
          var rows = (json.data || []).filter(function (r) { return Number(r.close) > 0; });
          if (rows.length > 0) {
            rows.sort(function (a, b) { return a.date.localeCompare(b.date); });
            var last = rows[rows.length - 1];
            var prev = rows.length >= 2 ? rows[rows.length - 2] : last;
            var closes = rows.map(function (r) { return Number(r.close); });
            results[code] = buildStatsFromCloses_(closes, Number(last.close), Number(prev.close));
            parsedOk = true;
          }
        }
      } catch (e) {}
      if (!parsedOk) stillMissing.push(code);
    }
  } catch (e) {
    stillMissing = missing.slice();
  }

  if (stillMissing.length === 0) return results;

  // 2) Yahoo Finance 並行備援（第一批：^TWII / .TW）
  var yReqs1 = stillMissing.map(function (code) {
    var sym = code === "TAIEX" ? "^TWII" : code + ".TW";
    return {
      url: "https://query1.finance.yahoo.com/v8/finance/chart/" + encodeURIComponent(sym) + "?range=2mo&interval=1d",
      muteHttpExceptions: true
    };
  });
  var otcCandidates = [];
  try {
    var yRes1 = UrlFetchApp.fetchAll(yReqs1);
    for (var j = 0; j < stillMissing.length; j++) {
      var c1 = stillMissing[j];
      var stat1 = parseYahooChartResponse_(yRes1[j]);
      if (stat1) {
        results[c1] = stat1;
      } else if (c1 !== "TAIEX") {
        otcCandidates.push(c1);
      }
    }
  } catch (e) {
    otcCandidates = stillMissing.filter(function (c) { return c !== "TAIEX"; });
  }

  // 3) Yahoo Finance 並行備援（第二批：上櫃 .TWO）
  if (otcCandidates.length > 0) {
    var yReqs2 = otcCandidates.map(function (code) {
      return {
        url: "https://query1.finance.yahoo.com/v8/finance/chart/" + encodeURIComponent(code + ".TWO") + "?range=2mo&interval=1d",
        muteHttpExceptions: true
      };
    });
    try {
      var yRes2 = UrlFetchApp.fetchAll(yReqs2);
      for (var k = 0; k < otcCandidates.length; k++) {
        var stat2 = parseYahooChartResponse_(yRes2[k]);
        if (stat2) results[otcCandidates[k]] = stat2;
      }
    } catch (e) {}
  }

  return results;
}

function parseYahooChartResponse_(res) {
  try {
    if (!res || res.getResponseCode() !== 200) return null;
    var yJson = JSON.parse(res.getContentText());
    var result = yJson.chart && yJson.chart.result && yJson.chart.result[0];
    var quote = result && result.indicators && result.indicators.quote && result.indicators.quote[0];
    if (!quote || !Array.isArray(quote.close)) return null;
    var yCloses = quote.close.filter(function (c) { return typeof c === "number" && c > 0; }).map(function (c) { return Number(c.toFixed(2)); });
    if (yCloses.length === 0) return null;
    var lastC = yCloses[yCloses.length - 1];
    var prevC = yCloses.length >= 2 ? yCloses[yCloses.length - 2] : lastC;
    return buildStatsFromCloses_(yCloses, lastC, prevC);
  } catch (e) {
    return null;
  }
}

function buildHtmlReport_(ctx) {
  var h = [];
  h.push('<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',\'Noto Sans TC\',sans-serif;background:#f1f5f9;padding:16px;color:#0f172a;">');
  h.push('<div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:16px;overflow:hidden;border:1px solid #e2e8f0;">');

  // Header
  h.push('<div style="background:#0f172a;color:#ffffff;padding:18px 20px;">');
  h.push('<div style="font-size:12px;color:#94a3b8;">Meridian 子午線 · 台股策略與紀律看板</div>');
  h.push('<div style="font-size:18px;font-weight:700;margin-top:4px;">📈 台股盤後重點日報 · ' + esc_(ctx.todayStr) + '</div>');
  h.push('</div>');

  h.push('<div style="padding:18px 20px;">');

  if (ctx.staleTop100Msg) {
    h.push('<div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:12px;padding:11px 13px;margin-bottom:14px;font-size:12px;line-height:1.55;font-weight:600;">' + esc_(ctx.staleTop100Msg) + '</div>');
  }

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
      var dLine = (typeof ctx.marketChips.dealerSelf === "number" && typeof ctx.marketChips.dealerHedge === "number")
        ? ('<br>自營自行 ' + fmtSigned_(ctx.marketChips.dealerSelf) + ' · 避險 ' + fmtSigned_(ctx.marketChips.dealerHedge))
        : (' · 自 ' + fmtSigned_(ctx.marketChips.dealer));
      h.push('<div style="font-size:11px;color:#475569;margin-top:2px;">外 ' + fmtSigned_(ctx.marketChips.foreign) + ' · 投 ' + fmtSigned_(ctx.marketChips.trust) + dLine + '</div>');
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
    if (ctx.top100 && Array.isArray(ctx.top100.topSubSectors) && ctx.top100.topSubSectors.length > 0) {
      var subHtml = ctx.top100.topSubSectors.map(function (s) {
        var sg = Number(s.avgChgPct || 0) >= 0 ? "+" : "";
        var col = Number(s.avgChgPct || 0) >= 0 ? "#dc2626" : "#059669";
        var ld = s.leaderCode ? (' · ' + esc_(s.leaderCode + " " + (s.leaderName || ""))) : '';
        return '<b>' + esc_(s.name) + '</b> <span style="color:' + col + ';font-weight:700;">' + sg + Number(s.avgChgPct || 0).toFixed(2) + '%</span><span style="color:#64748b;">' + ld + '</span>';
      }).join(' ｜ ');
      h.push('<div style="font-size:11.5px;color:#334155;background:#eff6ff;border:1px solid #dbeafe;border-radius:8px;padding:7px 10px;margin-bottom:8px;">🧭 <b>強勢次族群</b>：' + subHtml + '</div>');
    }
    var mvol = (ctx.top100 && ctx.top100.macro && ctx.top100.macro.marketVol) ? ctx.top100.macro.marketVol : null;
    if (mvol && mvol.highVolatility) {
      h.push('<div style="font-size:12px;color:#92400e;background:#fffbeb;border:1px solid #fde68a;border-radius:8px;padding:8px 10px;margin-bottom:8px;">⚠️ <b>高波動震盪警戒</b>（大盤近 5 日均振 ' + Number(mvol.avgRange5Pct || 0).toFixed(2) + '% · 大波動 ' + (mvol.bigSwingDays5 || 0) + '/5 日）：易雙巴洗盤，建議 13:05 尾盤確認止穩。</div>');
    }
    h.push('<table style="width:100%;border-collapse:collapse;font-size:12px;">');
    ctx.focusList.forEach(function (it) {
      var isBuy = it.score >= 80 && !(it.volSignal && String(it.volSignal).indexOf("⚠️") !== -1);
      var tagBg = isBuy ? "#fee2e2" : "#fef3c7";
      var tagCol = isBuy ? "#b91c1c" : "#92400e";
      var tagTxt = isBuy ? "BUY" : "WATCH";
      var plan = it.etfMode ? ("加碼區 " + it.safeBuyLow + "~" + it.safeBuyHigh) : ("損 " + it.stopLoss + " / 標 " + it.targetSell);
      var mktTag = it.market === "TPEX" ? ' <span style="background:#f3e8ff;color:#7e22ce;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">上櫃</span>' : '';
      var evTag = (it.isDisposition ? ' <span style="background:#ffe4e6;color:#be123c;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️處置</span>' : '')
        + (it.isExDivToday ? ' <span style="background:#fef3c7;color:#92400e;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">📅除息</span>' : (it.recentExDiv && it.recentExDiv.date ? ' <span style="background:#e0f2fe;color:#0369a1;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">除息' + esc_(String(it.recentExDiv.date).slice(5)) + '</span>' : ''))
        + (it.isNoPe ? ' <span style="background:#f1f5f9;color:#475569;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️無PE/虧損</span>' : '')
        + (it.isMarginKnife ? ' <span style="background:#ffedd5;color:#c2410c;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️融資接刀</span>' : '');
      var revTag = (!it.etfMode && typeof it.revYoY === "number") ? (' · 營收 ' + (it.revYoY >= 0 ? '+' : '') + it.revYoY.toFixed(1) + '%' + (it.revYoY > 0 ? '✅' : '')) : '';
      var rsTag = (typeof it.rs20 === "number") ? (' · RS20 ' + (it.rs20 >= 0 ? '+' : '') + it.rs20.toFixed(1) + '%') : '';
      var swTag = (!it.etfMode && it.highSwing) ? ' · ⚠️高洗盤' : '';
      h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
      h.push('<td style="padding:7px 4px;"><span style="background:' + tagBg + ';color:' + tagCol + ';padding:2px 6px;border-radius:6px;font-size:10px;font-weight:700;">' + tagTxt + '</span>' + mktTag + evTag + ' <b>' + esc_(it.code + " " + it.name) + '</b> <span style="color:#64748b;">(' + it.score + '分' + esc_(rsTag + revTag + swTag) + ')</span></td>');
      h.push('<td style="padding:7px 4px;text-align:right;white-space:nowrap;"><b>' + it.price + '</b> <span style="color:#64748b;font-size:11px;">' + esc_(plan) + '</span></td>');
      h.push('</tr>');
    });
    h.push('</table></div>');
  }

  // Top 100 Breakout Brief
  if (ctx.top100 && Array.isArray(ctx.top100.items) && ctx.top100.items.length > 0) {
    h.push('<div style="margin-bottom:18px;">');
    h.push('<div style="font-size:14px;font-weight:700;margin-bottom:6px;">🚀 強勢突破精選（共 ' + Number(ctx.breakoutCount || 0) + ' 檔）</div>');
    if (!ctx.breakoutList || ctx.breakoutList.length === 0) {
      h.push('<div style="font-size:12px;color:#64748b;background:#f8fafc;border-radius:8px;padding:8px 10px;">今日無符合量價條件之突破標的</div>');
    } else {
      h.push('<table style="width:100%;border-collapse:collapse;font-size:12px;">');
      ctx.breakoutList.forEach(function (it) {
        var vrTxt = it.volRatio ? ('量比 ' + Number(it.volRatio).toFixed(1) + 'x') : '';
        var chipTxt = typeof it.chipNet5 === "number" ? (' · 法人5日 ' + fmtSignedInt_(it.chipNet5) + '張') : '';
        var stopTxt = it.breakoutStop ? ('防守 ' + it.breakoutStop + (typeof it.atrStop === "number" ? (' / ATR ' + it.atrStop) : '')) : '-';
        h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
        var isCand = it.breakoutTier === "CANDIDATE";
        var bBg = isCand ? "#e0e7ff" : "#ffe4e6";
        var bCol = isCand ? "#3730a3" : "#be123c";
        var bTxt = isCand ? "候補" : "突破";
        var mktTag = it.market === "TPEX" ? ' <span style="background:#f3e8ff;color:#7e22ce;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">上櫃</span>' : '';
        var evTag = (it.isDisposition ? ' <span style="background:#ffe4e6;color:#be123c;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️處置</span>' : '')
          + (it.isExDivToday ? ' <span style="background:#fef3c7;color:#92400e;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">📅除息</span>' : (it.recentExDiv && it.recentExDiv.date ? ' <span style="background:#e0f2fe;color:#0369a1;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">除息' + esc_(String(it.recentExDiv.date).slice(5)) + '</span>' : ''))
          + (it.isNoPe ? ' <span style="background:#f1f5f9;color:#475569;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️無PE/虧損</span>' : '')
          + (it.isMarginKnife ? ' <span style="background:#ffedd5;color:#c2410c;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">⚠️融資接刀</span>' : '')
          + (it.highSwing ? ' <span style="background:#fef3c7;color:#92400e;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;">高洗盤</span>' : '');
        var rsTxt = (typeof it.rs20 === "number") ? (' · RS20 ' + (it.rs20 >= 0 ? '+' : '') + it.rs20.toFixed(1) + '%') : '';
        var revTxt = (!it.etfMode && typeof it.revYoY === "number") ? (' · 營收 ' + (it.revYoY >= 0 ? '+' : '') + it.revYoY.toFixed(1) + '%' + (it.revYoY > 0 ? '✅' : '')) : '';
        h.push('<td style="padding:7px 4px;"><span style="background:' + bBg + ';color:' + bCol + ';padding:2px 6px;border-radius:6px;font-size:10px;font-weight:700;">' + bTxt + '</span>' + mktTag + evTag + ' <b>' + esc_(it.code + " " + it.name) + '</b> <span style="color:#64748b;">(' + Number(it.momentumScore || 0) + '分)</span><br><span style="color:#64748b;font-size:11px;">' + esc_(vrTxt + rsTxt + chipTxt + revTxt) + '</span></td>');
        h.push('<td style="padding:7px 4px;text-align:right;white-space:nowrap;"><b>' + it.price + '</b><br><span style="color:#64748b;font-size:11px;">' + esc_(stopTxt) + '</span></td>');
        h.push('</tr>');
      });
      h.push('</table>');
    }
    h.push('</div>');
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
      var stBadgeBg = r.stratTag === "突破" ? "#ffe4e6" : (r.stratTag === "ETF" ? "#ecfdf5" : "#f1f5f9");
      var stBadgeCol = r.stratTag === "突破" ? "#be123c" : (r.stratTag === "ETF" ? "#047857" : "#334155");
      var hintHtml = r.guideHint ? ('<br><span style="color:#475569;font-size:11px;">' + esc_(r.guideHint) + '</span>') : '';
      h.push('<tr style="border-bottom:1px solid #f1f5f9;">');
      h.push('<td style="padding:8px 4px;"><span style="background:' + stBadgeBg + ';color:' + stBadgeCol + ';padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700;margin-right:4px;">' + esc_(r.stratTag) + '</span><b>' + esc_(r.code + " " + r.name) + '</b> <span style="background:' + r.statusBg + ';color:' + r.statusColor + ';padding:2px 6px;border-radius:999px;font-size:10px;font-weight:700;">' + esc_(r.statusLabel) + '</span><br><span style="color:#64748b;font-size:11px;">' + fmtNum_(r.shares) + ' 股 · 均 ' + r.avgCost + ' → 現 ' + r.curr + '</span>' + hintHtml + '</td>');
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
  h.push('<a href="https://qw181112.github.io/tw-stock/" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-size:12px;font-weight:700;padding:10px 18px;border-radius:10px;">開啟 Meridian 子午線 →</a>');
  h.push('<div style="font-size:11px;color:#94a3b8;margin-top:8px;">僅供盤後研究與策略試算參考，非投資建議。</div>');
  h.push('</div>');

  h.push('</div></div></div>');
  return h.join("");
}

function fetchStockNameMap_(top100Map, neededCodes, portfolio) {
  var map = {};
  if (top100Map) {
    Object.keys(top100Map).forEach(function (c) {
      if (top100Map[c] && top100Map[c].name) map[c] = top100Map[c].name;
    });
  }
  if (Array.isArray(portfolio)) {
    portfolio.forEach(function (h) {
      var c = String(h && h.code || "").trim().toUpperCase();
      if (c && h.name && !map[c]) map[c] = String(h.name).trim();
    });
  }
  var checkMissing = function () {
    return (neededCodes || []).some(function (c) {
      return c && c !== "TAIEX" && !map[c];
    });
  };
  if (!checkMissing()) return map;

  // 1) 嘗試 FinMind TaiwanStockInfo
  try {
    var res = UrlFetchApp.fetch("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo", { muteHttpExceptions: true });
    if (res.getResponseCode() === 200) {
      var json = JSON.parse(res.getContentText());
      (json.data || []).forEach(function (r) {
        var sid = String(r.stock_id || "").trim().toUpperCase();
        if (sid && r.stock_name && !map[sid]) {
          map[sid] = String(r.stock_name).trim();
        }
      });
    }
  } catch (e) {}

  if (!checkMissing()) return map;

  // 2) 備援：證交所 + 櫃買中心官方 OpenAPI（0 FinMind 額度、不限流）
  try {
    var exRes = UrlFetchApp.fetchAll([
      { url: "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", muteHttpExceptions: true },
      { url: "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", muteHttpExceptions: true }
    ]);
    if (exRes[0] && exRes[0].getResponseCode() === 200) {
      var twseList = JSON.parse(exRes[0].getContentText());
      (twseList || []).forEach(function (r) {
        var c = String(r.Code || "").trim().toUpperCase();
        if (c && r.Name && !map[c]) map[c] = String(r.Name).trim();
      });
    }
    if (exRes[1] && exRes[1].getResponseCode() === 200) {
      var tpexList = JSON.parse(exRes[1].getContentText());
      (tpexList || []).forEach(function (r) {
        var c = String(r.SecuritiesCompanyCode || "").trim().toUpperCase();
        if (c && r.CompanyName && !map[c]) map[c] = String(r.CompanyName).trim();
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

function buildStatsFromCloses_(closes, lastClose, prevClose) {
  var lows10 = closes.slice(-10);
  var highs20 = closes.slice(-20);
  var calcMa = function (n) {
    if (closes.length < n) return null;
    var s = 0;
    for (var i = closes.length - n; i < closes.length; i++) s += closes[i];
    return Number((s / n).toFixed(2));
  };
  return {
    close: lastClose,
    chg: Number((lastClose - prevClose).toFixed(2)),
    low10: Math.min.apply(null, lows10),
    high20: Math.max.apply(null, highs20),
    ma5: calcMa(5),
    ma10: calcMa(10),
    ma20: calcMa(20)
  };
}

function isPrototypeEtfCode_(code, name) {
  var c = String(code || "").trim().toUpperCase();
  var n = String(name || "").toUpperCase();
  if (c.indexOf("00") !== 0) return false;
  if (/[LR]$/.test(c) || n.indexOf("正2") !== -1 || n.indexOf("反1") !== -1) return false;
  return true;
}

function evaluateHoldingHealthGs_(h, info, it, curr, priceRoi, etfMode) {
  var code = String((h && h.code) || "").trim().toUpperCase();
  var avgCost = Number((h && h.avgCost) || 0);
  var halfSold = Boolean(h && h.halfSold);
  var rawStrat = String((h && h.strategy) || "").trim().toUpperCase();
  var isBreakoutStrat = (rawStrat === "BREAKOUT" || rawStrat === "強勢");
  var isProtoEtf = isPrototypeEtfCode_(code, (it && it.name) || (h && h.name) || "");

  if (isProtoEtf || (etfMode && !isBreakoutStrat && !/[LR]$/.test(code))) {
    var safeHigh = (it && Number(it.safeBuyHigh) > 0) ? Number(it.safeBuyHigh) : (info && info.ma20 ? Number((info.ma20 * 1.01).toFixed(2)) : 0);
    var safeLow = (it && Number(it.safeBuyLow) > 0) ? Number(it.safeBuyLow) : (info && info.low10 ? Number(info.low10) : 0);
    var inZone = safeHigh > 0 && curr <= safeHigh;
    return {
      stratTag: "ETF",
      statusLabel: inZone ? "進入加碼觀察區" : "ETF 長期續抱",
      statusColor: "#047857",
      statusBg: "#ecfdf5",
      guideHint: (safeLow > 0 && safeHigh > 0) ? ("原型 ETF 永不停損 · 逢低加碼區 " + safeLow + "～" + safeHigh) : "原型 ETF 長期配置不設短線停損"
    };
  }

  var ma5 = (it && typeof it.ma5 === "number") ? Number(it.ma5) : (info && info.ma5 ? Number(info.ma5) : null);
  var ma10 = (it && typeof it.ma10 === "number") ? Number(it.ma10) : (info && info.ma10 ? Number(info.ma10) : null);
  var ma20 = (it && typeof it.ma20 === "number") ? Number(it.ma20) : (info && info.ma20 ? Number(info.ma20) : null);
  var bias10 = (ma10 && ma10 > 0 && curr > 0) ? (((curr - ma10) / ma10) * 100) : null;
  var atrStop = (it && typeof it.atrStop === "number") ? Number(it.atrStop) : null;
  var volPeak60 = (it && typeof it.volPeak60 === "number") ? Number(it.volPeak60) : null;
  var keyBullLow20 = (it && typeof it.keyBullLow20 === "number") ? Number(it.keyBullLow20) : null;
  var recEx = (it && it.recentExDiv && Number(it.recentExDiv.gap) > 0) ? it.recentExDiv : null;
  var exGap = recEx ? Number(recEx.gap) : 0;
  var exAdjCurr = exGap > 0 ? Number((curr + exGap).toFixed(2)) : curr;

  if (isBreakoutStrat) {
    var bStop = (it && Number(it.breakoutStop) > 0)
      ? Number(it.breakoutStop)
      : Number(Math.min(curr * 0.96, Math.max(ma10 || curr * 0.94, curr * 0.94)).toFixed(1));
    var bParts = [];
    if (ma10) bParts.push("10MA " + ma10);
    if (bStop) bParts.push("突破守 " + bStop);
    if (keyBullLow20) bParts.push("紅K低 " + keyBullLow20);
    if (ma5) bParts.push("5MA " + ma5);
    var bRef = bParts.join(" / ");

    var broke10 = (ma10 && curr < ma10) || (bStop > 0 && curr <= bStop) || (keyBullLow20 && curr < keyBullLow20);
    var broke10WithEx = (ma10 && exAdjCurr < ma10) || (bStop > 0 && exAdjCurr <= bStop) || (keyBullLow20 && exAdjCurr < keyBullLow20);
    if (broke10 && exGap > 0 && !broke10WithEx) {
      return {
        stratTag: "突破",
        statusLabel: "除息貼息觀察中",
        statusColor: "#0369a1",
        statusBg: "#e0f2fe",
        guideHint: "近15日除息 " + String(recEx.date || "").slice(5) + "（息值 " + exGap + " 元）：含息價 " + exAdjCurr + " 仍守防線，豁免假破線警報"
      };
    }
    if (broke10) {
      return {
        stratTag: "突破",
        statusLabel: "跌破10MA/紅K(全出)",
        statusColor: "#b91c1c",
        statusBg: "#fef2f2",
        guideHint: "跌破突破核心防線（" + bRef + "），建議紀律全出"
      };
    }
    if (halfSold && avgCost > 0 && curr <= avgCost) {
      return {
        stratTag: "突破",
        statusLabel: "觸及成本保本線",
        statusColor: "#b91c1c",
        statusBg: "#fef2f2",
        guideHint: "剩餘半倉回落至成本保本價 " + avgCost + "，留意保本出場"
      };
    }
    if (bias10 !== null && bias10 >= 15.0) {
      return {
        stratTag: "突破",
        statusLabel: "乖離≥15%(過熱停利)",
        statusColor: "#047857",
        statusBg: "#ecfdf5",
        guideHint: "10MA 正乖離 +" + bias10.toFixed(1) + "% 過熱，建議分批停利鎖住獲利（" + bRef + "）"
      };
    }
    if (ma5 && curr < ma5) {
      return {
        stratTag: "突破",
        statusLabel: "跌破5MA(減碼50%+保本)",
        statusColor: "#b45309",
        statusBg: "#fffbeb",
        guideHint: "跌破 5MA (" + ma5 + ") 尚未破 10MA：先減碼 50%，剩餘拉成本價 " + avgCost + " 保本"
      };
    }
    if (halfSold || priceRoi >= 8.0) {
      return {
        stratTag: "突破",
        statusLabel: "強勢續抱(守成本保本)",
        statusColor: "#047857",
        statusBg: "#ecfdf5",
        guideHint: "獲利達標／已減碼：防守上移至成本 " + avgCost + " 與 5MA/10MA（" + bRef + "）"
      };
    }
    return {
      stratTag: "突破",
      statusLabel: "守穩5MA/10MA續抱",
      statusColor: "#1d4ed8",
      statusBg: "#eff6ff",
      guideHint: bRef || ("突破防守 " + bStop)
    };
  }

  // 預設：策略 A（穩健單）
  var baseStop = (it && Number(it.stopLoss) > 0)
    ? Number(it.stopLoss)
    : (info && info.low10 ? Number((info.low10 * 0.95).toFixed(1)) : Number((avgCost * 0.93).toFixed(1)));
  var targetSell = (it && Number(it.targetSell) > 0)
    ? Number(it.targetSell)
    : (info && info.high20 ? Number(Math.max(info.high20 * 1.02, curr * 1.07).toFixed(1)) : Number((avgCost * 1.1).toFixed(1)));
  var stopTxt = "守 " + baseStop + (atrStop ? (" (ATR " + atrStop + ")") : "") + " / 標 " + targetSell;

  if (baseStop > 0 && curr <= baseStop * 0.98) {
    if (exGap > 0 && exAdjCurr > baseStop) {
      return {
        stratTag: "穩健",
        statusLabel: "除息貼息觀察中",
        statusColor: "#0369a1",
        statusBg: "#e0f2fe",
        guideHint: "近15日除息 " + String(recEx.date || "").slice(5) + "（息值 " + exGap + " 元）：含息價 " + exAdjCurr + " 未跌破防守 " + baseStop + "，豁免假破線"
      };
    }
    return {
      stratTag: "穩健",
      statusLabel: "急殺安全閥(破防逾2%)",
      statusColor: "#991b1b",
      statusBg: "#fee2e2",
      guideHint: "跌破防守價 " + baseStop + " 逾 2% 觸發安全閥，嚴禁攤平、優先控管本金（" + stopTxt + "）"
    };
  }
  if (baseStop > 0 && curr <= baseStop) {
    if (exGap > 0 && exAdjCurr > baseStop) {
      return {
        stratTag: "穩健",
        statusLabel: "除息貼息觀察中",
        statusColor: "#0369a1",
        statusBg: "#e0f2fe",
        guideHint: "近15日除息 " + String(recEx.date || "").slice(5) + "（息值 " + exGap + " 元）：含息價 " + exAdjCurr + " 未跌破防守 " + baseStop + "，豁免假破線"
      };
    }
    return {
      stratTag: "穩健",
      statusLabel: "已跌破防守價",
      statusColor: "#b91c1c",
      statusBg: "#fef2f2",
      guideHint: "跌破防守參考價（" + stopTxt + "），留意尾盤是否站回或減碼"
    };
  }
  if (halfSold && avgCost > 0 && curr <= avgCost * 1.002) {
    return {
      stratTag: "穩健",
      statusLabel: "回測成本保本線",
      statusColor: "#b45309",
      statusBg: "#fffbeb",
      guideHint: "已減碼部位回測成本保本價 " + avgCost + "，嚴守不讓獲利變虧損"
    };
  }
  var hitTarget = targetSell > 0 && curr >= targetSell * 0.985;
  var hitPeak60 = volPeak60 && priceRoi > 0 && avgCost < volPeak60 && curr >= volPeak60 * 0.99;
  var hitBias8 = bias10 !== null && bias10 >= 8.0 && priceRoi > 0;
  if (!halfSold && (hitTarget || hitPeak60 || hitBias8)) {
    var reasonA = hitTarget ? ("觸及目標區 " + targetSell) : (hitPeak60 ? ("觸及60日大量壓力 " + volPeak60) : ("10MA乖離 +" + bias10.toFixed(1) + "%"));
    return {
      stratTag: "穩健",
      statusLabel: "減碼50%落袋(拉保本)",
      statusColor: "#047857",
      statusBg: "#ecfdf5",
      guideHint: reasonA + "：建議先減碼 50% 獲利落袋，剩餘部位防守上移至成本 " + avgCost + " 保本"
    };
  }
  if (halfSold || priceRoi >= 8.0) {
    return {
      stratTag: "穩健",
      statusLabel: "獲利保本續抱",
      statusColor: "#047857",
      statusBg: "#ecfdf5",
      guideHint: "帳面獲利≥8%／已減碼：防守上移至成本價 " + avgCost + " 保本續抱（原 " + stopTxt + "）"
    };
  }
  if (ma20 && curr < ma20) {
    if (exGap > 0 && exAdjCurr >= ma20) {
      return {
        stratTag: "穩健",
        statusLabel: "除息貼息觀察中",
        statusColor: "#0369a1",
        statusBg: "#e0f2fe",
        guideHint: "近15日除息 " + String(recEx.date || "").slice(5) + "（息值 " + exGap + " 元）：含息價 " + exAdjCurr + " 仍守月線 (" + ma20 + ")，豁免破線警戒"
      };
    }
    return {
      stratTag: "穩健",
      statusLabel: "跌破月線警戒",
      statusColor: "#b45309",
      statusBg: "#fffbeb",
      guideHint: "位於月線 (" + ma20 + ") 下方整理 · " + stopTxt
    };
  }
  return {
    stratTag: "穩健",
    statusLabel: "站穩月線續抱",
    statusColor: "#1d4ed8",
    statusBg: "#eff6ff",
    guideHint: stopTxt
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

function calcThermoRangeGs_(ma20Ratio, usdTwd, txSpread, txSynced) {
  var r = (ma20Ratio !== null && ma20Ratio !== undefined && !isNaN(ma20Ratio)) ? Number(ma20Ratio) : 0.5;
  var low, high, regime;
  if (r < 0.2) {
    low = 15; high = 30; regime = "偏空防守";
  } else if (r < 0.4) {
    low = 35; high = 50; regime = "弱勢整理";
  } else if (r < 0.6) {
    low = 55; high = 70; regime = "中性震盪";
  } else {
    low = 70; high = 85; regime = "偏多順勢";
  }
  if (Number(usdTwd || 0) >= 32.9) {
    low = Math.max(10, low - 10);
    high = Math.max(20, high - 10);
  } else if (txSynced && Number(txSpread || 0) > 30) {
    low = Math.min(75, low + 5);
    high = Math.min(85, high + 5);
  }
  return low + "%–" + high + "%（" + regime + "）";
}

function fetchGeminiDailySummary_(ctx) {
  var props = PropertiesService.getScriptProperties();
  var apiKey = props.getProperty("GEMINI_API_KEY");
  if (!apiKey) return "";

  var customModel = props.getProperty("GEMINI_MODEL");
  var detectedModel = props.getProperty("GEMINI_DETECTED_MODEL");
  var queue = [];
  if (customModel) queue.push(customModel);
  ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"].forEach(function (m) {
    if (queue.indexOf(m) === -1) queue.push(m);
  });
  if (detectedModel && queue.indexOf(detectedModel) === -1) queue.push(detectedModel);

  var taiexPct = (ctx.taiex && (ctx.taiex.close - ctx.taiex.chg) > 0)
    ? fmtSigned_((ctx.taiex.chg / (ctx.taiex.close - ctx.taiex.chg)) * 100) + "%"
    : "";
  var taiexStr = ctx.taiex ? ("加權" + ctx.taiex.close + "(" + fmtSigned_(ctx.taiex.chg) + (taiexPct ? "/" + taiexPct : "") + ")") : "";
  var chipStr = ctx.marketChips ? ("三大法人合計" + fmtSigned_(ctx.marketChips.total) + "億(外資" + fmtSigned_(ctx.marketChips.foreign) + "/投信" + fmtSigned_(ctx.marketChips.trust) + ")") : "";
  var brObj = (ctx.top100 && ctx.top100.breadth && ctx.top100.breadth.total > 0) ? ctx.top100.breadth : null;
  var ma20Ratio = brObj ? (brObj.aboveMa20Count / brObj.total) : null;
  var brStr = brObj
    ? ("站上20MA月線比例為" + Math.round(ma20Ratio * 100) + "%(" + brObj.aboveMa20Count + "/" + brObj.total + "檔)")
    : "";
  var macro = (ctx.top100 && ctx.top100.macro) ? ctx.top100.macro : {};
  var usdTwd = Number(macro.usdTwd || 0);
  var txSpread = Number(macro.txSpread || 0);
  var txSynced = Boolean(macro.txDayDate && macro.latestMarketDate && String(macro.txDayDate).slice(0, 10) === String(macro.latestMarketDate).slice(0, 10));
  var fxStr = usdTwd > 0 ? ("USD/TWD " + usdTwd.toFixed(3)) : "";
  var thermoRange = calcThermoRangeGs_(ma20Ratio, usdTwd, txSpread, txSynced);

  var breakoutStr = "";
  if (ctx.top100 && Array.isArray(ctx.top100.items) && ctx.top100.items.length > 0) {
    var bCount = Number(ctx.breakoutCount || 0);
    var mainCnt = 0;
    var candCnt = 0;
    (ctx.breakoutAll || ctx.breakoutList || []).forEach(function (it) {
      if (it.breakoutTier === "CANDIDATE") candCnt++;
      else mainCnt++;
    });
    var top2Str = (ctx.breakoutList || []).slice(0, 2).map(function (it) {
      var lbl = it.breakoutTier === "CANDIDATE" ? "候補" : "突破";
      return it.code + (it.name || "") + "[" + lbl + "/" + Number(it.momentumScore || 0) + "分/量比" + Number(it.volRatio || 0).toFixed(1) + "x]";
    }).join("、");
    breakoutStr = bCount > 0
      ? ("今日強勢突破共" + bCount + "檔（正統突破" + mainCnt + "檔、轉強候補" + candCnt + "檔），代表股為" + top2Str)
      : "今日強勢突破共0檔（無符合量價條件之突破標的）";
  }

  var pfStr = ctx.pfRows.slice(0, 8).map(function (r) {
    var wPct = ctx.totalVal > 0 ? ((r.val / ctx.totalVal) * 100).toFixed(1) : "0.0";
    return r.code + r.name + "(" + r.shares + "股/佔" + wPct + "%/損益" + fmtSigned_(r.roi) + "%)";
  }).join("、");

  var prompt = "你是親切務實的台股盤後總教練，請用繁體中文（台灣慣用語、禁止簡體、錯字或 Markdown 星號）寫精簡 5 句話大白話（約210~250字，文末註明僅供復盤參考、非投資建議）。嚴格遵守：\n- 數字一律用阿拉伯數字與%（如4.61%、48%、50%–65%、32.955），禁止寫成國字「百分之四」「四成八」。\n- 全程用投資新手聽得懂的白話；站上月線低於50%時，不可寫「全面強彈」，應誠實說明主要是權值股在撐盤、多數中小型股還沒跟上。\n- 若持股代號後面沒有提供中文公司名稱，請直接寫代號（例如 1432），嚴禁自行猜測或編造公司名稱。\n- 部位建議統一講「持股比例維持 " + thermoRange + "」（嚴禁寫「現金水位」，也不可自行改寫成別的成數）。\n- 前2句白話說明今日法人買賣、台幣匯率與站上月線比例反映的真實強弱及明日開盤觀察重點；第3句白話點評今日強勢突破股家數與代表股反映的追價力道（若為0檔則說明盤面尚缺乏追價共識，嚴禁編造強勢股）；後2句依各檔實際股數、佔比%與損益%精準點評持股集中度（大部位與僅幾股的極小零股要分開看，賺錢與虧錢標的也不可混為一談）。\n數據(" + ctx.todayStr + ")：" + taiexStr + "、" + chipStr + (fxStr ? "、" + fxStr : "") + "、" + brStr + (breakoutStr ? "、" + breakoutStr : "") + "、建議持股區間" + thermoRange + "；持股(總市值約" + Math.round(ctx.totalVal) + "元)：" + (pfStr || "尚無");

  var saw404 = false;
  var aiStartMs = Date.now();
  var totalStartMs = ctx.runStartMs || aiStartMs;
  for (var i = 0; i < queue.length; i++) {
    if (Date.now() - totalStartMs > 150000 || Date.now() - aiStartMs > 120000) {
      Logger.log("總耗時或 AI 耗時達安全上限，略過剩餘備援模型以優先寄信");
      return "";
    }
    var r = callGeminiGsOnce_(queue[i], apiKey, prompt);
    if (r.text) return r.text;
    if (r.status === 400 || r.status === 403) return "";
    if (r.status === 404) saw404 = true;
  }

  if (saw404 && Date.now() - totalStartMs <= 150000) {
    var nextModel = detectLatestGeminiModelGs_(apiKey);
    if (nextModel && Date.now() - totalStartMs <= 150000) {
      props.setProperty("GEMINI_DETECTED_MODEL", nextModel);
      var r2 = callGeminiGsOnce_(nextModel, apiKey, prompt);
      if (r2.text) return r2.text;
    }
  }
  return "";
}

function callGeminiGsOnce_(model, apiKey, promptText) {
  var t0 = Date.now();
  try {
    Logger.log("呼叫 Gemini 模型：" + model);
    var url = "https://generativelanguage.googleapis.com/v1beta/models/" + encodeURIComponent(model) + ":generateContent?key=" + encodeURIComponent(apiKey);
    var res = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      muteHttpExceptions: true,
      payload: JSON.stringify({
        contents: [{ parts: [{ text: promptText }] }],
        generationConfig: { maxOutputTokens: 4096 }
      })
    });
    var code = res.getResponseCode();
    var sec = ((Date.now() - t0) / 1000).toFixed(1);
    if (code !== 200) {
      Logger.log("Gemini " + model + " 回應 HTTP " + code + "（耗時 " + sec + " 秒）");
      return { status: code, text: "" };
    }
    var json = JSON.parse(res.getContentText());
    var cand = json.candidates && json.candidates[0];
    var parts = cand && cand.content && cand.content.parts;
    var txt = parts
      ? parts.filter(function (p) { return !p.thought; }).map(function (p) { return p.text || ""; }).join("").trim()
      : "";
    if (!txt || cand.finishReason === "MAX_TOKENS") {
      Logger.log("模型 " + model + " 回應不完整 (finishReason=" + (cand && cand.finishReason) + "，耗時 " + sec + " 秒)，切換備援模型");
      return { status: 503, text: "" };
    }
    Logger.log("Gemini " + model + " 生成成功（耗時 " + sec + " 秒）");
    return { status: 200, text: cleanAiTextGs_(txt) };
  } catch (e) {
    Logger.log("Gemini " + model + " 連線異常（耗時 " + ((Date.now() - t0) / 1000).toFixed(1) + " 秒）：" + e);
    return { status: 0, text: "" };
  }
}

function cleanAiTextGs_(str) {
  return String(str || "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*\*/g, "")
    .replace(/^#{1,6}\s+/gm, "")
    .trim();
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
      if (/^gemini-(1\.0|1\.5|2\.0|2\.5)(?:-|$)/i.test(lower) || lower === "gemini-pro") return false;
      for (var j = 0; j < excluded.length; j++) {
        if (lower.indexOf(excluded[j]) !== -1) return false;
      }
      return true;
    }).map(function (m) { return String(m.name || "").replace(/^models\//, ""); });
    if (list.length === 0) return null;
    var parseVer = function (id) {
      var m = id.toLowerCase().match(/^gemini-(\d+)(?:\.(\d+))?/);
      return m ? [Number(m[1]), Number(m[2] || 0)] : [0, 0];
    };
    var rank = function (id) {
      var l = id.toLowerCase();
      if (l.indexOf("lite") !== -1) return 0;
      if (l.indexOf("flash") !== -1) return 1;
      if (l.indexOf("hydrogen") !== -1) return 2;
      return 3;
    };
    list.sort(function (a, b) {
      var va = parseVer(a), vb = parseVer(b);
      return (vb[0] - va[0]) || (vb[1] - va[1]) || (rank(a) - rank(b)) || b.localeCompare(a);
    });
    return list[0];
  } catch (e) {
    return null;
  }
}

// =========================================================================
// 自動觸發 GitHub Actions（解決免費版 cron 延遲／丟包，確保 17:00 寄信前有當日最新資料）
// 使用前請先至 Apps Script「專案設定 → 指令碼屬性」新增：
//   屬性名稱：GITHUB_TOKEN
//   屬性值：GitHub Fine-grained PAT（僅需開放 tw-stock 的 Actions: Read and write）
// 並手動執行一次 setupGithubScanTrigger() 建立每日 16:15–16:30 觸發器。
// =========================================================================
function triggerGithubDailyScan() {
  var tz = "Asia/Taipei";
  var now = new Date();
  var dayName = Utilities.formatDate(now, tz, "EEE");
  if (dayName === "Sat" || dayName === "Sun") {
    Logger.log("週末休市，略過觸發 GitHub Actions (" + dayName + ")");
    return;
  }

  var props = PropertiesService.getScriptProperties();
  var token = String(props.getProperty("GITHUB_TOKEN") || "").trim();
  if (!token) {
    Logger.log("未設定 GITHUB_TOKEN：請至「專案設定 → 指令碼屬性」新增 GITHUB_TOKEN 後再執行。");
    return;
  }

  var todayStr = Utilities.formatDate(now, tz, "yyyy-MM-dd");
  var top100 = fetchTop100Json_();
  var updatedDay = top100 && top100.updatedAt ? String(top100.updatedAt).slice(0, 10) : "";
  var marketDay = top100 && top100.macro && top100.macro.latestMarketDate
    ? String(top100.macro.latestMarketDate).slice(0, 10)
    : "";
  if (updatedDay === todayStr && marketDay === todayStr) {
    Logger.log("今日 top100.json 已更新完成 (" + top100.updatedAt + ")，略過重複觸發。");
    return;
  }

  var url = "https://api.github.com/repos/qw181112/tw-stock/actions/workflows/daily_scan.yml/dispatches";
  var res = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    muteHttpExceptions: true,
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "tw-stock-apps-script"
    },
    payload: JSON.stringify({ ref: "main" })
  });

  var code = res.getResponseCode();
  if (code === 204) {
    Logger.log("已成功觸發 GitHub Actions (Daily TWSE Top 100 Scan)！日期：" + todayStr);
  } else {
    Logger.log("觸發 GitHub Actions 失敗，HTTP " + code + "：" + res.getContentText());
  }
}

// 一鍵建立／重置每日 16:15–16:30（台北時間）觸發器（可重複執行，不會產生重複觸發器）
function setupGithubScanTrigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "triggerGithubDailyScan") {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger("triggerGithubDailyScan")
    .timeBased()
    .everyDays(1)
    .atHour(16)
    .nearMinute(15)
    .inTimezone("Asia/Taipei")
    .create();
  Logger.log("已建立每日觸發器：triggerGithubDailyScan（台北時間每日 16:15–16:30，週末自動跳過）");
}

// =========================================================================
// 準時叫醒 GitHub Actions（平日 08:15 觸發 Morning Global Macro Brief）
// 共用指令碼屬性 GITHUB_TOKEN；手動執行一次 setupMorningBriefTrigger() 即可。
// =========================================================================
function triggerGithubMorningBrief() {
  var tz = "Asia/Taipei";
  var now = new Date();
  var dayName = Utilities.formatDate(now, tz, "EEE");
  if (dayName === "Sat" || dayName === "Sun") {
    Logger.log("週末休市，略過觸發盤前國際快訊 (" + dayName + ")");
    return;
  }

  var props = PropertiesService.getScriptProperties();
  var token = String(props.getProperty("GITHUB_TOKEN") || "").trim();
  if (!token) {
    Logger.log("未設定 GITHUB_TOKEN：請至「專案設定 → 指令碼屬性」新增 GITHUB_TOKEN 後再執行。");
    return;
  }

  var todayStr = Utilities.formatDate(now, tz, "yyyy-MM-dd");
  try {
    var gbRes = UrlFetchApp.fetch("https://qw181112.github.io/tw-stock/global_brief.json?t=" + Date.now(), { muteHttpExceptions: true });
    if (gbRes.getResponseCode() === 200) {
      var gb = JSON.parse(gbRes.getContentText());
      if (gb && String(gb.updatedAt || "").slice(0, 10) === todayStr) {
        Logger.log("今日盤前 global_brief.json 已更新完成 (" + gb.updatedAt + ")，略過重複觸發。");
        return;
      }
    }
  } catch (e) {}

  var url = "https://api.github.com/repos/qw181112/tw-stock/actions/workflows/morning_global_brief.yml/dispatches";
  var res = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    muteHttpExceptions: true,
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "tw-stock-apps-script"
    },
    payload: JSON.stringify({ ref: "main" })
  });

  var code = res.getResponseCode();
  if (code === 204) {
    Logger.log("已成功觸發 GitHub Actions (Morning Global Macro Brief)！日期：" + todayStr);
  } else {
    Logger.log("觸發盤前國際快訊失敗，HTTP " + code + "：" + res.getContentText());
  }
}

function setupMorningBriefTrigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "triggerGithubMorningBrief") {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger("triggerGithubMorningBrief")
    .timeBased()
    .everyDays(1)
    .atHour(8)
    .nearMinute(15)
    .inTimezone("Asia/Taipei")
    .create();
  Logger.log("已建立每日觸發器：triggerGithubMorningBrief（台北時間每日 08:15–08:30，週末自動跳過）");
}

// =========================================================================
// 盤中 11:00 戰情速報（方式 B：出門免開電腦，直接寄手機友善彩色 HTML 信）
// 追蹤範圍：我的持股 ＋ 我的投資組合 1 ＋ 穩健低接前 10 ＋ 強勢飆股前 10
// 請手動執行一次 setupIntradayTrigger() 建立平日 11:00 觸發器；
// 若想在非盤中時段先預覽寄信效果，可手動執行 testSendIntradayStockAlert()。
// =========================================================================
function sendIntradayStockAlert() {
  sendIntradayStockAlert_(false);
}

function testSendIntradayStockAlert() {
  sendIntradayStockAlert_(true);
}

function setupIntradayTrigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "sendIntradayStockAlert") {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger("sendIntradayStockAlert")
    .timeBased()
    .everyDays(1)
    .atHour(11)
    .nearMinute(0)
    .inTimezone("Asia/Taipei")
    .create();
  Logger.log("已建立每日觸發器：sendIntradayStockAlert（台北時間每日 11:00 左右，週末與國定假日自動跳過）");
}

function sendIntradayStockAlert_(forceSend) {
  var runStartMs = Date.now();
  var tz = "Asia/Taipei";
  var now = new Date();
  var dayName = Utilities.formatDate(now, tz, "EEE");
  var todayStr = Utilities.formatDate(now, tz, "yyyy-MM-dd");
  var timeStr = Utilities.formatDate(now, tz, "HH:mm");

  if (!forceSend && (dayName === "Sat" || dayName === "Sun")) {
    Logger.log("週末休市，略過盤中 11:00 速報 (" + dayName + ")");
    return;
  }

  var top100 = fetchTop100Json_();
  if (!top100 || !Array.isArray(top100.items) || top100.items.length === 0) {
    Logger.log("無法載入 top100.json，略過盤中 11:00 速報。");
    return;
  }

  var topMap = {};
  top100.items.forEach(function (it) {
    if (it && it.code) topMap[String(it.code).trim().toUpperCase()] = it;
  });

  // 嚴守三端一致排序：穩健低接前 10 / 強勢飆股前 10
  var steadyList = top100.items.slice().sort(function (a, b) {
    var wa = a.volSignal && String(a.volSignal).indexOf("⚠️") !== -1 ? 1 : 0;
    var wb = b.volSignal && String(b.volSignal).indexOf("⚠️") !== -1 ? 1 : 0;
    return wa - wb || Number(b.score || 0) - Number(a.score || 0);
  }).slice(0, 10);

  var breakoutList = top100.items.filter(function (it) { return Boolean(it.isBreakout); }).slice().sort(function (a, b) {
    var wa = a.breakoutReasons && String(a.breakoutReasons).indexOf("⚠️") !== -1 ? 1 : 0;
    var wb = b.breakoutReasons && String(b.breakoutReasons).indexOf("⚠️") !== -1 ? 1 : 0;
    var ta = a.breakoutTier === "CANDIDATE" ? 1 : 0;
    var tb = b.breakoutTier === "CANDIDATE" ? 1 : 0;
    return wa - wb || ta - tb || Number(b.momentumScore || 0) - Number(a.momentumScore || 0);
  }).slice(0, 10);

  // 讀取 Google Sheets 內的個人持股與「我的投資組合 1」
  var portfolio = [];
  var group1Name = "我的投資組合 1";
  var group1Codes = [];
  try {
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var sheet = ss.getSheetByName("SyncData");
    var raw = sheet ? sheet.getRange("A1").getValue() : "";
    if (raw) {
      var sync = JSON.parse(raw);
      portfolio = Array.isArray(sync.portfolio) ? sync.portfolio : [];
      if (Array.isArray(sync.watchlistGroups) && sync.watchlistGroups.length > 0) {
        group1Name = sync.watchlistGroups[0].name || "我的投資組合 1";
        group1Codes = Array.isArray(sync.watchlistGroups[0].codes) ? sync.watchlistGroups[0].codes : [];
      } else if (Array.isArray(sync.watchlist)) {
        group1Codes = sync.watchlist.slice(0, 12);
      }
    }
  } catch (e) {
    Logger.log("讀取 SyncData 警告：" + e);
  }

  // 收集全部去重代號，批次抓取盤中即時報價（TWSE MIS 主抓 + Yahoo 備援）
  var allCodes = [];
  var seen = {};
  var pushCode = function (rawCode) {
    var c = String(rawCode || "").trim().toUpperCase();
    if (c && !seen[c]) {
      seen[c] = true;
      allCodes.push(c);
    }
  };
  portfolio.forEach(function (h) { pushCode(h.code); });
  group1Codes.forEach(pushCode);
  steadyList.forEach(function (it) { pushCode(it.code); });
  breakoutList.forEach(function (it) { pushCode(it.code); });

  var quotes = fetchIntradayQuotesGs_(allCodes);
  var hasTodayQuote = false;
  var sampleDate = "";
  Object.keys(quotes).forEach(function (k) {
    if (quotes[k] && quotes[k].date) {
      if (!sampleDate) sampleDate = quotes[k].date;
      if (quotes[k].date === todayStr) hasTodayQuote = true;
    }
  });

  if (!forceSend && !hasTodayQuote) {
    Logger.log("今日 (" + todayStr + ") 無盤中即時報價（可能為國定假日休市，最近報價日：" + sampleDate + "），略過盤中速報寄信。");
    return;
  }

  // 大盤溫度計（與網站及盤後日報 100% 一致，含同日同步台指價差防呆）
  var br = top100.breadth || {};
  var macro = top100.macro || {};
  var brTotal = Number(br.total || 100);
  var above20 = Number(br.aboveMa20Count || 0);
  var above20Pct = brTotal > 0 ? Math.round((above20 / brTotal) * 100) : 50;
  var usdTwd = Number(macro.usdTwd || 32.0);
  var txSpread = Number(macro.txSpread || 0);
  var txSynced = Boolean(macro.txDayDate && macro.latestMarketDate && String(macro.txDayDate).slice(0, 10) === String(macro.latestMarketDate).slice(0, 10));
  var thermoRange = calcThermoRangeGs_(above20Pct / 100, usdTwd, txSpread, txSynced);

  var esc = function (s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  };
  var fmtChgHtml = function (pct) {
    var n = Number(pct || 0);
    var color = n >= 0 ? "#dc2626" : "#059669";
    var sign = n > 0 ? "+" : "";
    return "<span style=\"color:" + color + ";font-weight:700;\">" + sign + n.toFixed(2) + "%</span>";
  };
  var fmtChips = function (it) {
    if (!it || it.chipNet5 == null) return "--";
    var n = Math.round(Number(it.chipNet5));
    return (n > 0 ? "+" : "") + n + "張";
  };
  var classifySteady = function (price, chg, it) {
    var low = Number(it.safeBuyLow || 0);
    var high = Number(it.safeBuyHigh || 0);
    var stop = Number(it.stopLoss || 0);
    var isEtf = Boolean(it.etfMode) || String(it.code || "").indexOf("00") === 0;
    if (!isEtf && stop > 0 && price < stop) return { label: "⚠️ 跌破防守價", bg: "#fef2f2", fg: "#b91c1c" };
    if (chg >= 7.0) return { label: "⚠️ 盤中急拉勿追", bg: "#fffbeb", fg: "#b45309" };
    if (low > 0 && high > 0) {
      if (price >= low && price <= high) return { label: "🟢 落入低接區", bg: "#ecfdf5", fg: "#047857" };
      if (price < low) return isEtf ? { label: "🟢 ETF加碼區下緣", bg: "#ecfdf5", fg: "#047857" } : { label: "🟡 測試支撐", bg: "#fefce8", fg: "#a16207" };
      if (((price - high) / high) * 100 <= 1.5) return { label: "🟡 接近買點上緣", bg: "#fefce8", fg: "#a16207" };
    }
    return { label: "續等回測", bg: "#f1f5f9", fg: "#475569" };
  };
  var classifyBreakout = function (price, chg, it) {
    var stop = Number(it.breakoutStop || 0);
    var chg5 = Number(it.chg5Pct || 0);
    if (stop > 0 && price < stop) return { label: "⚠️ 跌破10日防守", bg: "#fef2f2", fg: "#b91c1c" };
    if (chg >= 7.5) return { label: "⚠️ 盤中過熱勿追", bg: "#fffbeb", fg: "#b45309" };
    if (chg5 > 15) return { label: "⚠️ 5日已大漲勿追", bg: "#fffbeb", fg: "#b45309" };
    if (chg >= 0) return { label: "🔴 守穩多頭續強", bg: "#fff1f2", fg: "#be123c" };
    return { label: "🟡 回測未破防守", bg: "#fefce8", fg: "#a16207" };
  };
  var fmtRevShort = function (it) {
    if (!it || it.etfMode || typeof it.revYoY !== "number") return "";
    return "｜營收" + (it.revYoY >= 0 ? "+" : "") + it.revYoY.toFixed(1) + "%" + (it.revYoY > 0 ? "✅" : "");
  };
  var fmtMktBadge = function (it) {
    return (it && it.market === "TPEX") ? " <span style=\"background:#f3e8ff;color:#7e22ce;padding:1px 4px;border-radius:4px;font-size:10px;font-weight:700;\">上櫃</span>" : "";
  };
  var badgeHtml = function (st) {
    return "<span style=\"display:inline-block;padding:2px 6px;border-radius:6px;font-size:11px;font-weight:700;background:" + st.bg + ";color:" + st.fg + ";\">" + esc(st.label) + "</span>";
  };

  // 統計重點焦點（供 AI 寫白話提醒與純文字版）
  var steadyHits = [];
  var breakoutStrong = [];
  var alerts = [];

  var breakoutRowsHtml = breakoutList.map(function (it) {
    var c = String(it.code || "").toUpperCase();
    var q = quotes[c];
    var price = q ? q.price : Number(it.price || 0);
    var chg = q ? q.chgPct : Number(it.chgPct || 0);
    var st = classifyBreakout(price, chg, it);
    var tierLbl = it.breakoutTier === "CANDIDATE" ? "候補" : "正統";
    if (st.label.indexOf("跌破") !== -1) alerts.push(c + (it.name || "") + "跌破防守價" + it.breakoutStop);
    else if (st.label.indexOf("續強") !== -1) breakoutStrong.push(c + (it.name || "") + "(" + (chg > 0 ? "+" : "") + chg.toFixed(1) + "%)");
    return "<tr>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;font-weight:700;\">" + esc(c + " " + (it.name || "")) + fmtMktBadge(it) + "<br><span style=\"font-size:10px;color:#64748b;\">" + tierLbl + "｜法人5日 " + esc(fmtChips(it) + fmtRevShort(it)) + "</span></td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + price.toFixed(2) + "<br>" + fmtChgHtml(chg) + "</td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;font-size:12px;\">" + esc(it.breakoutStop || "--") + "</td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + badgeHtml(st) + "</td>" +
      "</tr>";
  }).join("");

  var steadyRowsHtml = steadyList.map(function (it) {
    var c = String(it.code || "").toUpperCase();
    var q = quotes[c];
    var price = q ? q.price : Number(it.price || 0);
    var chg = q ? q.chgPct : Number(it.chgPct || 0);
    var st = classifySteady(price, chg, it);
    if (st.label.indexOf("低接") !== -1 || st.label.indexOf("加碼") !== -1) {
      steadyHits.push(c + (it.name || "") + "(" + price.toFixed(1) + "元)");
    } else if (st.label.indexOf("跌破") !== -1) {
      alerts.push(c + (it.name || "") + "跌破防守價" + it.stopLoss);
    }
    return "<tr>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;font-weight:700;\">" + esc(c + " " + (it.name || "")) + fmtMktBadge(it) + "<br><span style=\"font-size:10px;color:#64748b;\">" + esc(it.score || "--") + "分｜法人5日 " + esc(fmtChips(it) + fmtRevShort(it)) + "</span></td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + price.toFixed(2) + "<br>" + fmtChgHtml(chg) + "</td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;font-size:11px;\">" + esc(it.safeBuyLow + "–" + it.safeBuyHigh) + "</td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + badgeHtml(st) + "</td>" +
      "</tr>";
  }).join("");

  var totalMv = 0;
  var totalCost = 0;
  var totalNetPnl = 0;
  var pfPrepared = portfolio.map(function (h) {
    var c = String(h.code || "").trim().toUpperCase();
    var shares = Number(h.shares != null ? h.shares : (h.qty || 0));
    var avgCost = Number(h.avgCost != null ? h.avgCost : (h.cost || 0));
    var q = quotes[c];
    var it = topMap[c];
    var price = q ? q.price : (it ? Number(it.price || avgCost) : avgCost);
    var chg = q ? q.chgPct : 0;
    var isEtf = c.indexOf("00") === 0;
    var cost = shares * avgCost;
    var mv = price * shares;
    var taxRate = isEtf ? 0.001 : 0.003;
    var netPnl = Math.round(mv - cost - Math.floor(mv * 0.001425) - Math.floor(mv * taxRate));
    var roi = cost > 0 ? (netPnl / cost) * 100 : 0;
    totalCost += cost;
    totalMv += mv;
    totalNetPnl += netPnl;
    return { code: c, name: (it && it.name) || (q && q.name) || h.name || c, shares: shares, avgCost: avgCost, price: price, chg: chg, mv: mv, netPnl: netPnl, roi: roi, isEtf: isEtf, it: it, rawHolding: h };
  });

  var pfRowsHtml = pfPrepared.map(function (p) {
    var wPct = totalMv > 0 ? (p.mv / totalMv) * 100 : 0;
    var isTiny = p.shares < 100 && wPct < 1.0;
    var st = p.isEtf
      ? { label: isTiny ? "極小零股" : "ETF 長期續抱", bg: isTiny ? "#f1f5f9" : "#ecfdf5", fg: isTiny ? "#475569" : "#047857" }
      : { label: isTiny ? "極小零股" : "續抱觀察", bg: "#f1f5f9", fg: "#475569" };
    if (!isTiny) {
      var priceRoi = p.avgCost > 0 ? ((p.price - p.avgCost) / p.avgCost) * 100 : 0;
      var ev = evaluateHoldingHealthGs_(p.rawHolding, null, p.it || null, p.price, priceRoi, p.isEtf);
      st = { label: ev.statusLabel, bg: ev.statusBg, fg: ev.statusColor };
      if (ev.statusColor === "#b91c1c" || ev.statusColor === "#991b1b") {
        alerts.push("持股[" + ev.stratTag + "]" + p.code + p.name + "：" + ev.statusLabel);
      }
      if (!p.it && wPct > 40 && ev.statusLabel.indexOf("續抱") !== -1) {
        st = { label: "⚠️ 佔比>40%", bg: "#fffbeb", fg: "#b45309" };
      }
    }
    var pnlColor = p.netPnl >= 0 ? "#dc2626" : "#059669";
    return "<tr>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;font-weight:700;\">" + esc(p.code + " " + p.name) + "<br><span style=\"font-size:10px;color:#64748b;\">" + p.shares.toLocaleString() + "股(" + wPct.toFixed(1) + "%)｜均價 " + p.avgCost + "｜<span style=\"color:" + pnlColor + ";font-weight:700;\">" + (p.netPnl >= 0 ? "+" : "") + p.netPnl.toLocaleString() + "元 (" + (p.roi >= 0 ? "+" : "") + p.roi.toFixed(1) + "%)</span></span></td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + p.price.toFixed(2) + "<br>" + fmtChgHtml(p.chg) + "</td>" +
      "<td style=\"padding:7px 6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + badgeHtml(st) + "</td>" +
      "</tr>";
  }).join("");
  if (pfRowsHtml && totalMv > 0) {
    var totRoi = totalCost > 0 ? (totalNetPnl / totalCost) * 100 : 0;
    var totColor = totalNetPnl >= 0 ? "#dc2626" : "#059669";
    pfRowsHtml += "<tr><td colspan=\"3\" style=\"padding:8px 6px 2px;font-size:11px;color:#334155;\">總市值約 <b>" + Math.round(totalMv).toLocaleString() + "</b> 元｜淨損益 <b style=\"color:" + totColor + ";\">" + (totalNetPnl >= 0 ? "+" : "") + Math.round(totalNetPnl).toLocaleString() + " 元 (" + (totRoi >= 0 ? "+" : "") + totRoi.toFixed(1) + "%)</b></td></tr>";
  }

  var g1RowsHtml = group1Codes.slice(0, 15).map(function (rawCode) {
    var c = String(rawCode || "").trim().toUpperCase();
    var q = quotes[c];
    var it = topMap[c];
    var name = (it && it.name) || (q && q.name) || c;
    var price = q ? q.price : (it ? Number(it.price || 0) : 0);
    var chg = q ? q.chgPct : 0;
    var st = it
      ? (it.isBreakout ? classifyBreakout(price, chg, it) : classifySteady(price, chg, it))
      : (chg >= 7 ? { label: "⚠️ 急漲勿追", bg: "#fffbeb", fg: "#b45309" } : (chg <= -2 ? { label: "🟢 盤中回檔", bg: "#ecfdf5", fg: "#047857" } : { label: "盤中震盪", bg: "#f1f5f9", fg: "#475569" }));
    return "<tr>" +
      "<td style=\"padding:6px;border-bottom:1px solid #e2e8f0;font-weight:700;\">" + esc(c + " " + name) + (it ? "<br><span style=\"font-size:10px;color:#64748b;\">法人5日 " + esc(fmtChips(it)) + "</span>" : "") + "</td>" +
      "<td style=\"padding:6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + (price ? price.toFixed(2) : "--") + "<br>" + fmtChgHtml(chg) + "</td>" +
      "<td style=\"padding:6px;border-bottom:1px solid #e2e8f0;text-align:right;\">" + badgeHtml(st) + "</td>" +
      "</tr>";
  }).join("");

  // 呼叫 Gemini 寫 4 句白話盤中操作節奏提醒（嚴守最新模型與文案規範）
  var aiNote = "";
  try {
    var props = PropertiesService.getScriptProperties();
    var apiKey = String(props.getProperty("GEMINI_API_KEY") || "").trim();
    if (apiKey) {
      var customModel = String(props.getProperty("GEMINI_MODEL") || "").trim();
      var detected = String(props.getProperty("GEMINI_DETECTED_MODEL") || "").trim();
      var queue = [customModel, "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen", detected].filter(function (m, idx, arr) {
        return Boolean(m) && arr.indexOf(m) === idx;
      });
      var prompt = "你是親切務實的台股盤中教練，請用繁體中文（台灣慣用語、阿拉伯數字與%、禁止 Markdown 星號、禁止使用「現金水位」一詞）寫 4 句話大白話盤中操作節奏（約140~180字，文末附「僅供盤中觀察參考，非投資建議」）。" +
        "數據(" + todayStr + " " + timeStr + ")：大盤溫度計建議持股比例" + thermoRange + "（站上月線" + above20Pct + "%）；" +
        "穩健低接觸發名單：" + (steadyHits.slice(0, 5).join("、") || "目前無進入買點區") + "；" +
        "強勢飆股續強名單：" + (breakoutStrong.slice(0, 5).join("、") || "目前無") + "；" +
        "跌破防守警示：" + (alerts.slice(0, 5).join("、") || "目前無跌破防守") + "。請具體提醒穩健派、追強派與持股防守紀律。";
      var saw404 = false;
      for (var qi = 0; qi < queue.length; qi++) {
        var r = callGeminiGsOnce_(queue[qi], apiKey, prompt);
        if (r.text) { aiNote = r.text; break; }
        if (r.status === 400 || r.status === 403) break;
        if (r.status === 404) saw404 = true;
      }
      if (!aiNote && saw404) {
        var nextModel = detectLatestGeminiModelGs_(apiKey);
        if (nextModel) {
          props.setProperty("GEMINI_DETECTED_MODEL", nextModel);
          var r2 = callGeminiGsOnce_(nextModel, apiKey, prompt);
          if (r2.text) aiNote = r2.text;
        }
      }
    }
  } catch (e) {
    Logger.log("盤中 AI 摘要略過：" + e);
  }

  var htmlBody =
    "<div style=\"font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Noto Sans TC',sans-serif;max-width:640px;margin:0 auto;color:#0f172a;background:#f8fafc;padding:14px;\">" +
      "<div style=\"background:#0f172a;color:#ffffff;padding:16px;border-radius:14px;\">" +
        "<div style=\"font-size:12px;color:#94a3b8;\">台股盤中 11:00 戰情速報（" + esc(todayStr + " " + timeStr) + (hasTodayQuote ? "" : "・非盤中測試") + "）</div>" +
        "<div style=\"font-size:18px;font-weight:800;margin-top:4px;\">建議持股比例：" + esc(thermoRange) + "</div>" +
        "<div style=\"font-size:12px;color:#cbd5e1;margin-top:4px;\">盤後基準日 " + esc(macro.latestMarketDate || "--") + "｜站上月線 " + above20Pct + "%｜USD/TWD " + usdTwd.toFixed(3) + "</div>" +
      "</div>" +
      (aiNote ? "<div style=\"background:#eef2ff;border:1px solid #c7d2fe;border-radius:12px;padding:12px;margin-top:12px;font-size:13px;line-height:1.65;color:#1e1b4b;\"><b>✨ AI 盤中操作節奏提醒</b><br>" + esc(aiNote).replace(/\n/g, "<br>") + "</div>" : "") +
      (pfRowsHtml ? "<div style=\"background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:12px;margin-top:12px;\"><div style=\"font-weight:800;font-size:14px;margin-bottom:6px;\">💼 我的持股盤中體檢</div><table style=\"width:100%;border-collapse:collapse;font-size:12px;\">" + pfRowsHtml + "</table></div>" : "") +
      "<div style=\"background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:12px;margin-top:12px;\"><div style=\"font-weight:800;font-size:14px;margin-bottom:6px;\">🔥 強勢飆股前 10（現價 vs 10日線防守）</div><table style=\"width:100%;border-collapse:collapse;font-size:12px;\">" + (breakoutRowsHtml || "<tr><td style=\"padding:8px;color:#64748b;\">今日無符合條件之強勢突破標的</td></tr>") + "</table></div>" +
      "<div style=\"background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:12px;margin-top:12px;\"><div style=\"font-weight:800;font-size:14px;margin-bottom:6px;\">🛡️ 穩健低接前 10（現價 vs 買點區間）</div><table style=\"width:100%;border-collapse:collapse;font-size:12px;\">" + steadyRowsHtml + "</table></div>" +
      (g1RowsHtml ? "<div style=\"background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:12px;margin-top:12px;\"><div style=\"font-weight:800;font-size:14px;margin-bottom:6px;\">⭐ " + esc(group1Name) + "</div><table style=\"width:100%;border-collapse:collapse;font-size:12px;\">" + g1RowsHtml + "</table></div>" : "") +
      "<div style=\"font-size:11px;color:#64748b;text-align:center;margin-top:14px;\">僅供盤中觀察參考，非投資建議｜<a href=\"https://qw181112.github.io/tw-stock/\" style=\"color:#2563eb;\">開啟 Meridian 子午線</a></div>" +
    "</div>";

  var plainBody = "【台股盤中 11:00 戰情速報】" + todayStr + " " + timeStr +
    "\n建議持股比例：" + thermoRange +
    "\n穩健低接進入買點區：" + (steadyHits.join("、") || "無") +
    "\n強勢飆股守穩續強：" + (breakoutStrong.join("、") || "無") +
    "\n跌破防守警示：" + (alerts.join("、") || "無") +
    (aiNote ? "\n\nAI 提醒：\n" + aiNote : "") +
    "\n\n僅供盤中觀察參考，非投資建議。";

  var recipient = Session.getEffectiveUser().getEmail();
  MailApp.sendEmail({
    to: recipient,
    subject: "⏰ 台股盤中 11:00 戰情速報 (" + todayStr + ")" + (alerts.length > 0 ? "｜⚠️ " + alerts.length + " 檔防守警示" : "｜低接 " + steadyHits.length + " / 續強 " + breakoutStrong.length),
    body: plainBody,
    htmlBody: htmlBody
  });
  Logger.log("已寄出盤中 11:00 戰情速報，耗時：" + ((Date.now() - runStartMs) / 1000).toFixed(2) + " 秒");
}

function fetchIntradayQuotesGs_(codes) {
  var quotes = {};
  if (!codes || codes.length === 0) return quotes;
  var parseNum = function (v) {
    if (v == null || v === "" || v === "-") return null;
    var n = Number(String(v).replace(/,/g, "").trim());
    return isNaN(n) ? null : n;
  };
  var tz = "Asia/Taipei";

  // 1) 先嘗試證交所 MIS（附加瀏覽器標頭；若 Google 雲端 IP 被擋則不中斷，自動交給 Yahoo 並行備援）
  var chunkSize = 20;
  for (var i = 0; i < codes.length; i += chunkSize) {
    var chunk = codes.slice(i, i + chunkSize);
    var exCh = chunk.map(function (c) { return "tse_" + c + ".tw|otc_" + c + ".tw"; }).join("|");
    var url = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=" + encodeURIComponent(exCh) + "&json=1&delay=0";
    try {
      var res = UrlFetchApp.fetch(url, {
        muteHttpExceptions: true,
        headers: {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
          "Referer": "https://mis.twse.com.tw/stock/fibest.jsp"
        }
      });
      if (res.getResponseCode() !== 200) continue;
      var data = JSON.parse(res.getContentText());
      var arr = data.msgArray || [];
      for (var j = 0; j < arr.length; j++) {
        var row = arr[j];
        var c = String(row.c || "").trim().toUpperCase();
        if (!c) continue;
        var prev = parseNum(row.y);
        var z = parseNum(row.z);
        if (z === null) {
          var bParts = String(row.b || "").split("_").map(parseNum).filter(function (x) { return x !== null; });
          var aParts = String(row.a || "").split("_").map(parseNum).filter(function (x) { return x !== null; });
          if (bParts.length > 0 && aParts.length > 0) z = (bParts[0] + aParts[0]) / 2;
          else if (bParts.length > 0) z = bParts[0];
          else if (aParts.length > 0) z = aParts[0];
          else if (prev !== null) z = prev;
        }
        if (z === null) continue;
        var vol = parseNum(row.v) || 0;
        var d = String(row.d || "");
        var dateFmt = d.length === 8 ? (d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6, 8)) : "";
        var chgPct = (prev && prev > 0) ? ((z - prev) / prev) * 100 : 0;
        if (!quotes[c] || vol > quotes[c].volLots) {
          quotes[c] = {
            code: c,
            name: String(row.n || c),
            price: z,
            prevClose: prev,
            chgPct: chgPct,
            volLots: Math.round(vol),
            date: dateFmt
          };
        }
      }
    } catch (e) {
      Logger.log("TWSE MIS 暫無法連線，自動改走 Yahoo 並行即時報價備援");
      break;
    }
  }

  // 2) Yahoo Finance fetchAll 並行批次補抓（先查上市 .TW，未命中再查上櫃 .TWO）
  var fetchYahooBatch = function (targetCodes, suffix) {
    if (!targetCodes || targetCodes.length === 0) return;
    var reqs = targetCodes.map(function (c) {
      return {
        url: "https://query1.finance.yahoo.com/v8/finance/chart/" + encodeURIComponent(c + suffix) + "?interval=5m&range=1d",
        muteHttpExceptions: true,
        headers: { "User-Agent": "Mozilla/5.0" }
      };
    });
    try {
      var resps = UrlFetchApp.fetchAll(reqs);
      for (var k = 0; k < resps.length; k++) {
        var code = targetCodes[k];
        if (quotes[code]) continue;
        if (resps[k].getResponseCode() !== 200) continue;
        try {
          var j = JSON.parse(resps[k].getContentText());
          var meta = j && j.chart && j.chart.result && j.chart.result[0] && j.chart.result[0].meta;
          if (!meta) continue;
          var price = parseNum(meta.regularMarketPrice);
          var prev = parseNum(meta.chartPreviousClose != null ? meta.chartPreviousClose : meta.previousClose);
          if (price === null) continue;
          var chgPct = (prev && prev > 0) ? ((price - prev) / prev) * 100 : 0;
          var ts = meta.regularMarketTime ? Number(meta.regularMarketTime) * 1000 : 0;
          var dateFmt = ts > 0 ? Utilities.formatDate(new Date(ts), tz, "yyyy-MM-dd") : "";
          quotes[code] = {
            code: code,
            name: String(meta.shortName || code),
            price: price,
            prevClose: prev,
            chgPct: chgPct,
            volLots: Math.round((parseNum(meta.regularMarketVolume) || 0) / 1000),
            date: dateFmt
          };
        } catch (parseErr) {}
      }
    } catch (batchErr) {
      Logger.log("Yahoo 批次抓價異常 (" + suffix + ")：" + batchErr);
    }
  };

  var missingTw = codes.filter(function (c) { return !quotes[c]; });
  if (missingTw.length > 0) fetchYahooBatch(missingTw, ".TW");
  var missingOtc = codes.filter(function (c) { return !quotes[c]; });
  if (missingOtc.length > 0) fetchYahooBatch(missingOtc, ".TWO");

  return quotes;
}

// =========================================================================
// 元大證券「台股定期定額扣款結果通知」全自動讀信入帳（唯讀 Gmail，不刪改信件）
// 建議在 Apps Script 觸發條件設定：每日 21:00–22:00 執行 syncYuantaDcaFromGmail
// =========================================================================
function syncYuantaDcaFromGmail() {
  var tz = "Asia/Taipei";
  var DCA_START_DATE = "2026-12-12"; // 只自動入帳此日期（含）之後的扣款，避免重複計入先前已手動更新之紀錄
  var QUERY = 'from:webmaster@mhu.yuanta.com.tw subject:"元大證券台股定期定額扣款結果通知" newer_than:14d';

  var props = PropertiesService.getScriptProperties();
  var processedIds = [];
  try {
    processedIds = JSON.parse(props.getProperty("YUANTA_DCA_PROCESSED_IDS") || "[]");
    if (!Array.isArray(processedIds)) processedIds = [];
  } catch (e) {
    processedIds = [];
  }
  var processedSet = {};
  processedIds.forEach(function (id) { processedSet[id] = true; });

  var threads = GmailApp.search(QUERY, 0, 10);
  if (!threads || threads.length === 0) {
    Logger.log("近期無元大定期定額扣款結果通知信。");
    return;
  }

  // 收集尚未處理之信件（由舊到新排序，確保均價計算順序正確）
  var pendingMsgs = [];
  threads.forEach(function (th) {
    th.getMessages().forEach(function (msg) {
      var id = msg.getId();
      if (!processedSet[id]) pendingMsgs.push(msg);
    });
  });
  if (pendingMsgs.length === 0) {
    Logger.log("所有近期元大定期定額通知信皆已處理過，略過。");
    return;
  }
  pendingMsgs.sort(function (a, b) { return a.getDate().getTime() - b.getDate().getTime(); });

  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var syncSheet = ss.getSheetByName("SyncData") || ss.insertSheet("SyncData");
  var rawSync = syncSheet.getRange("A1").getValue() || "{}";
  var syncObj = {};
  try {
    syncObj = JSON.parse(rawSync);
  } catch (e) {
    Logger.log("SyncData JSON 解析失敗，中止自動入帳以保護原資料：" + e);
    return;
  }
  if (!Array.isArray(syncObj.portfolio)) syncObj.portfolio = [];

  var nameToCode = buildYuantaNameMap_(syncObj.portfolio);
  var appliedLogs = [];
  var unmatchedLogs = [];
  var newlyProcessed = [];
  var portfolioChanged = false;

  pendingMsgs.forEach(function (msg) {
    var msgId = msg.getId();
    var html = msg.getBody() || "";
    var rows = parseYuantaDcaRows_(html);
    if (rows.length === 0) {
      Logger.log("信件 " + msgId + " 未解析到有效成交列（可能全部未成交），略過。");
      newlyProcessed.push(msgId);
      return;
    }

    var anyEligible = false;
    var msgAllMatched = true;

    rows.forEach(function (row) {
      if (row.tradeDate < DCA_START_DATE) {
        Logger.log("扣款日 " + row.tradeDate + " 早於起始日 " + DCA_START_DATE + "，略過：" + row.stockName);
        return;
      }
      anyEligible = true;
      var normName = normalizeStockName_(row.stockName);
      var code = nameToCode[normName] || "";

      // 若名稱對照不到，再嘗試模糊包含比對既有持股
      if (!code) {
        for (var i = 0; i < syncObj.portfolio.length; i++) {
          var pn = normalizeStockName_(syncObj.portfolio[i].name || "");
          if (pn && (pn === normName || pn.indexOf(normName) >= 0 || normName.indexOf(pn) >= 0)) {
            code = String(syncObj.portfolio[i].code || "").trim().toUpperCase();
            break;
          }
        }
      }

      if (!code) {
        msgAllMatched = false;
        unmatchedLogs.push({
          tradeDate: row.tradeDate,
          stockName: row.stockName,
          shares: row.shares,
          price: row.price,
          msgId: msgId
        });
        return;
      }

      // 尋找或新增持股項目並重算加權平均成本
      var target = null;
      for (var j = 0; j < syncObj.portfolio.length; j++) {
        if (String(syncObj.portfolio[j].code || "").trim().toUpperCase() === code) {
          target = syncObj.portfolio[j];
          break;
        }
      }

      var oldShares = target ? Number(target.shares || 0) : 0;
      var oldAvg = target ? Number(target.avgCost || 0) : 0;
      var newShares = oldShares + row.shares;
      var newAvg = newShares > 0
        ? Math.round(((oldShares * oldAvg + row.shares * row.price) / newShares) * 100) / 100
        : row.price;

      if (target) {
        target.shares = newShares;
        target.avgCost = newAvg;
        if (!target.name) target.name = row.stockName;
      } else {
        syncObj.portfolio.push({
          code: code,
          name: row.stockName,
          shares: newShares,
          avgCost: newAvg
        });
      }

      portfolioChanged = true;
      appliedLogs.push({
        processedAt: Utilities.formatDate(new Date(), tz, "yyyy-MM-dd HH:mm:ss"),
        tradeDate: row.tradeDate,
        code: code,
        stockName: row.stockName,
        buyShares: row.shares,
        buyPrice: row.price,
        oldShares: oldShares,
        oldAvg: oldAvg,
        newShares: newShares,
        newAvg: newAvg,
        msgId: msgId
      });
    });

    // 只有當整封信皆無未辨識標的時才標記為已處理；若早於起始日亦直接標記避免每次重掃
    if (!anyEligible || msgAllMatched) {
      newlyProcessed.push(msgId);
    }
  });

  if (portfolioChanged) {
    syncObj.updatedAt = Utilities.formatDate(new Date(), tz, "yyyy-MM-dd HH:mm:ss");
    writeSheetWithRollingBackup_(syncSheet, JSON.stringify(syncObj));
    appendYuantaDcaLog_(ss, appliedLogs);
  }

  if (newlyProcessed.length > 0) {
    newlyProcessed.forEach(function (id) {
      if (!processedSet[id]) {
        processedIds.push(id);
        processedSet[id] = true;
      }
    });
    if (processedIds.length > 120) {
      processedIds = processedIds.slice(processedIds.length - 120);
    }
    props.setProperty("YUANTA_DCA_PROCESSED_IDS", JSON.stringify(processedIds));
  }

  // 有實際入帳或未辨識標的時，寄送簡短確認信（沒扣款的日子完全靜默）
  if (appliedLogs.length > 0 || unmatchedLogs.length > 0) {
    sendYuantaDcaNotifyMail_(appliedLogs, unmatchedLogs, tz);
  } else {
    Logger.log("元大定期定額巡邏完成：無須入帳之新扣款紀錄。");
  }
}

function normalizeStockName_(name) {
  return String(name || "")
    .replace(/&nbsp;/gi, "")
    .replace(/[\s　\-－（）()]/g, "")
    .trim();
}

function parseYuantaDcaRows_(html) {
  var rows = [];
  if (!html) return rows;
  var trMatches = html.match(/<tr[\s\S]*?<\/tr>/gi) || [];
  var colIdx = null;

  for (var i = 0; i < trMatches.length; i++) {
    var tr = trMatches[i];
    var tdMatches = tr.match(/<t[dh][^>]*>[\s\S]*?<\/t[dh]>/gi) || [];
    if (tdMatches.length < 5) continue;

    var cells = tdMatches.map(function (cell) {
      return cell
        .replace(/<[^>]+>/g, " ")
        .replace(/&nbsp;/gi, " ")
        .replace(/\s+/g, " ")
        .trim();
    });

    // 偵測表頭列
    if (cells.join("|").indexOf("標的名稱") >= 0 && cells.join("|").indexOf("買進股數") >= 0) {
      colIdx = { date: -1, name: -1, shares: -1, price: -1 };
      for (var c = 0; c < cells.length; c++) {
        if (cells[c].indexOf("實際扣款日期") >= 0) colIdx.date = c;
        else if (cells[c].indexOf("標的名稱") >= 0) colIdx.name = c;
        else if (cells[c].indexOf("買進股數") >= 0) colIdx.shares = c;
        else if (cells[c].indexOf("成交單價") >= 0) colIdx.price = c;
      }
      continue;
    }

    if (!colIdx || colIdx.name < 0 || colIdx.shares < 0 || colIdx.price < 0) continue;

    var rawDate = colIdx.date >= 0 ? (cells[colIdx.date] || "") : "";
    var dateMatch = rawDate.match(/(\d{4})[\/\-](\d{1,2})[\/\-](\d{1,2})/);
    if (!dateMatch) continue;
    var tradeDate = dateMatch[1] + "-" + ("0" + dateMatch[2]).slice(-2) + "-" + ("0" + dateMatch[3]).slice(-2);

    var stockName = String(cells[colIdx.name] || "").trim();
    var shares = parseFloat(String(cells[colIdx.shares] || "").replace(/,/g, ""));
    var price = parseFloat(String(cells[colIdx.price] || "").replace(/,/g, ""));
    if (!stockName || isNaN(shares) || shares <= 0 || isNaN(price) || price <= 0) continue;

    rows.push({
      tradeDate: tradeDate,
      stockName: stockName,
      shares: Math.round(shares),
      price: price
    });
  }
  return rows;
}

function buildYuantaNameMap_(portfolio) {
  var map = {};
  var put = function (name, code) {
    var k = normalizeStockName_(name);
    if (k && code && !map[k]) map[k] = String(code).trim().toUpperCase();
  };

  // 第 1 層：優先使用使用者既有持股清單中的名稱對應
  (portfolio || []).forEach(function (h) {
    if (h && h.code && h.name) put(h.name, h.code);
  });

  // 第 2 層：常見定期定額 ETF 與權值股對照表
  var builtin = {
    "元大台灣50": "0050",
    "元大高股息": "0056",
    "國泰永續高股息": "00878",
    "群益台灣精選高息": "00919",
    "元大台灣高息低波": "00713",
    "富邦台50": "006208",
    "復華台灣科技優息": "00929",
    "元大台灣價值高息": "00940",
    "國泰台灣領袖50": "00922",
    "群益台ESG低碳50": "00923",
    "元大臺灣ESG永續": "00850",
    "富邦公司治理": "00692",
    "統一FANG+": "00757",
    "國泰費城半導體": "00830",
    "凱基優選高股息30": "00915",
    "大華優利高填息30": "00918",
    "統一台灣高息動能": "00939",
    "元大台灣50正2": "00631L",
    "台積電": "2330",
    "鴻海": "2317",
    "聯發科": "2454",
    "台達電": "2308",
    "中華電": "2412",
    "富邦金": "2881",
    "國泰金": "2882",
    "玉山金": "2884",
    "兆豐金": "2886",
    "中信金": "2891",
    "第一金": "2892"
  };
  Object.keys(builtin).forEach(function (k) { put(k, builtin[k]); });

  // 第 3 層：從 top100.json 補充其餘熱門股名稱
  try {
    var resp = UrlFetchApp.fetch("https://qw181112.github.io/tw-stock/top100.json", { muteHttpExceptions: true });
    if (resp.getResponseCode() === 200) {
      var top = JSON.parse(resp.getContentText());
      (top.items || []).forEach(function (it) {
        if (it && it.code && it.name) put(it.name, it.code);
      });
    }
  } catch (e) {}

  return map;
}

function appendYuantaDcaLog_(ss, logs) {
  if (!logs || logs.length === 0) return;
  var logSheet = ss.getSheetByName("DcaLog") || ss.insertSheet("DcaLog");
  if (logSheet.getLastRow() === 0) {
    logSheet.appendRow(["處理時間", "扣款日期", "代號", "標的名稱", "買進股數", "成交單價", "舊股數", "舊均價", "新股數", "新均價", "信件ID"]);
  }
  logs.forEach(function (x) {
    logSheet.appendRow([
      x.processedAt, x.tradeDate, x.code, x.stockName,
      x.buyShares, x.buyPrice, x.oldShares, x.oldAvg,
      x.newShares, x.newAvg, x.msgId
    ]);
  });
}

function sendYuantaDcaNotifyMail_(appliedLogs, unmatchedLogs, tz) {
  var email = Session.getActiveUser().getEmail();
  if (!email) return;
  var todayStr = Utilities.formatDate(new Date(), tz, "yyyy-MM-dd");
  var lines = ["Meridian 子午線已自動同步元大定期定額成交明細至 Google Sheets（SyncData）：\n"];

  if (appliedLogs.length > 0) {
    lines.push("【已自動入帳並重算均價】");
    appliedLogs.forEach(function (x) {
      lines.push(
        "• " + x.tradeDate + "｜" + x.code + " " + x.stockName +
        "：+" + x.buyShares + " 股 @ " + x.buyPrice +
        "（" + x.oldShares + " 股/" + x.oldAvg + " → " + x.newShares + " 股/" + x.newAvg + "）"
      );
    });
    lines.push("\n下次開啟 Meridian 網頁版將自動同步最新股數與均價，詳細稽核記錄已存入試算表 DcaLog 分頁。");
  }

  if (unmatchedLogs.length > 0) {
    lines.push("\n【以下標的暫無法自動對應代號，請手動補入帳一次】");
    unmatchedLogs.forEach(function (u) {
      lines.push("• " + u.tradeDate + "｜" + u.stockName + "：+" + u.shares + " 股 @ " + u.price);
    });
  }

  MailApp.sendEmail({
    to: email,
    subject: "【Meridian 定期定額自動入帳】" + todayStr + " 共更新 " + appliedLogs.length + " 筆持股",
    body: lines.join("\n")
  });
}


