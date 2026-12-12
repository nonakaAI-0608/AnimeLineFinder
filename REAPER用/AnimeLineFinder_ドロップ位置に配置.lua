-- AnimeLineFinder: ドロップした位置にセリフを配置する（REAPER用の常駐スクリプト）
--
-- AnimeLineFinder の「♪ REAPERへ」をドラッグすると、REAPERはトラックテンプレートとして
-- 読み込むため、アイテムは0秒（または編集カーソル）に置かれます。
-- このスクリプトを動かしておくと、AnimeLineFinder から入ったトラックを見つけた瞬間に、
-- アイテムをマウスポインタの時刻（＝ドロップした位置）へ移動します。
-- スナップがオンならグリッドに合わせます。
--
-- 使い方：AnimeLineFinder の設定タブ「REAPER連携」の「REAPER起動時に…自動で動かす」がオン（既定）なら、
--         REAPERの Scripts\__startup.lua に登録され、REAPERを起動するたびに自動で動きます。
--         手動で使う場合は、REAPERの「アクション」→「アクションリストを表示」→「新規アクション」→
--         「ReaScriptを読み込み」でこのファイルを選んで実行します。もう一度実行するとオフになります。
--         （手動で動かした分はREAPERを閉じるとオフに戻ります）
-- js_ReaScriptAPI（ReaPackで入手）があると、トラック名の欄などタイムライン以外へのドロップを区別できます。

local EXT_KEY = 'P_EXT:AnimeLineFinder'
local known_tracks = -1

local function mouse_time()
  local x, y = reaper.GetMousePosition()
  if reaper.JS_Window_FindChildByID then
    local arrange = reaper.JS_Window_FindChildByID(reaper.GetMainHwnd(), 1000)
    if arrange and reaper.JS_Window_FromPoint(x, y) ~= arrange then
      return nil -- dropped on the track headers or the mixer, not the timeline
    end
  end
  -- Time under the pointer (screen x); outside the visible range means not over the timeline.
  local t = reaper.GetSet_ArrangeView2(0, false, x, x + 1)
  local view_start, view_end = reaper.GetSet_ArrangeView2(0, false, 0, 0)
  if not t or t < view_start - 0.001 or t > view_end + 0.001 then
    return nil
  end
  if reaper.GetToggleCommandState(1157) == 1 then -- snapping on
    t = reaper.SnapToGrid(0, t)
  end
  return math.max(0, t)
end

local function place(track, t)
  -- Collect first: moving an item re-sorts the track's item list.
  local items, first = {}, math.huge
  for i = 0, reaper.CountTrackMediaItems(track) - 1 do
    local item = reaper.GetTrackMediaItem(track, i)
    local pos = reaper.GetMediaItemInfo_Value(item, 'D_POSITION')
    items[#items + 1] = {item, pos}
    if pos < first then first = pos end
  end
  if #items == 0 then
    return
  end
  local delta = t - first
  if math.abs(delta) < 0.0005 then
    return
  end
  reaper.Undo_BeginBlock()
  for _, entry in ipairs(items) do
    reaper.SetMediaItemInfo_Value(entry[1], 'D_POSITION', entry[2] + delta)
  end
  reaper.UpdateArrange()
  reaper.Undo_EndBlock('AnimeLineFinder: ドロップ位置へ移動', 4)
end

local function check()
  local n = reaper.CountTracks(0)
  if n ~= known_tracks then
    known_tracks = n
    for i = 0, n - 1 do
      local track = reaper.GetTrack(0, i)
      local ok, mark = reaper.GetSetMediaTrackInfo_String(track, EXT_KEY, '', false)
      if ok and mark == 'drop' then
        reaper.GetSetMediaTrackInfo_String(track, EXT_KEY, '', true) -- handle each drop once
        local t = mouse_time()
        if t then
          place(track, t)
        end
      end
    end
  end
  reaper.defer(check)
end

-- Run as an action: running it again turns it off quietly (no "already running" prompt),
-- and the toolbar/action list shows the on/off state. From __startup.lua it simply runs.
local _, _, section, command = reaper.get_action_context()
if command and command > 0 then
  if reaper.set_action_options then
    reaper.set_action_options(1 | 4) -- 1: re-run terminates this instance, 4: toggle state on
    reaper.atexit(function() reaper.set_action_options(8) end) -- toggle state off
  else
    reaper.SetToggleCommandState(section, command, 1)
    reaper.RefreshToolbar2(section, command)
    reaper.atexit(function()
      reaper.SetToggleCommandState(section, command, 0)
      reaper.RefreshToolbar2(section, command)
    end)
  end
end
check()
