package com.desktopwidgets.companion;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.view.View;
import android.widget.RemoteViews;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public class TodoWidget extends AppWidgetProvider {
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final String ACTION_REFRESH = "refresh";
    private static final String ACTION_TOGGLE_TASK = "toggle_task";
    private static final String EXTRA_TASK_ID = "task_id";
    private static final int MAX_TASKS = 5;

    @Override
    public void onReceive(Context context, Intent intent) {
        super.onReceive(context, intent);
        String action = intent == null ? null : intent.getAction();
        int taskId = intent == null ? -1 : intent.getIntExtra(EXTRA_TASK_ID, -1);
        PendingResult pending = goAsync();
        WORKER.execute(() -> {
            try {
                if (ACTION_TOGGLE_TASK.equals(action) && taskId >= 0) {
                    JSONObject body = new JSONObject();
                    try {
                        body.put("id", taskId);
                    } catch (JSONException ignored) {
                    }
                    CompanionHttp.postJson(context, "/api/todo/toggle", body);
                }
                refresh(context);
            } finally {
                pending.finish();
            }
        });
    }

    static void refresh(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, TodoWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject todo = CompanionHttp.fetchAndCache(context, "/api/todo", CompanionHttp.CACHE_TODO);
        JSONObject goals = CompanionHttp.fetchAndCache(context, "/api/goals", CompanionHttp.CACHE_GOALS);
        render(context, manager, ids, todo, goals);
    }

    static void refreshFromCache(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, TodoWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject todo = CompanionHttp.readCache(context, CompanionHttp.CACHE_TODO);
        JSONObject goals = CompanionHttp.readCache(context, CompanionHttp.CACHE_GOALS);
        render(context, manager, ids, todo, goals);
    }

    private static void render(
        Context context,
        AppWidgetManager manager,
        int[] ids,
        JSONObject todo,
        JSONObject goals
    ) {
        String hostUrl = CompanionHttp.getHost(context);
        String focusText = resolveFocus(goals, hostUrl);

        List<JSONObject> openTasks = new ArrayList<>();
        if (todo != null) {
            JSONArray tasks = todo.optJSONArray("tasks");
            if (tasks != null) {
                for (int i = 0; i < tasks.length(); i++) {
                    JSONObject task = tasks.optJSONObject(i);
                    if (task != null && !task.optBoolean("done", false)) {
                        openTasks.add(task);
                    }
                }
            }
        }
        int openCount = todo == null ? openTasks.size() : todo.optInt("open_count", openTasks.size());

        for (int id : ids) {
            RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_todo);
            views.setTextViewText(R.id.todo_count, openCount + " open");
            views.setTextViewText(R.id.todo_focus, focusText);

            PendingIntent openIntent = CompanionHttp.navigatePendingIntent(
                context, 2000 + id, "Todo", null, null
            );
            views.setOnClickPendingIntent(R.id.todo_title, openIntent);
            views.setOnClickPendingIntent(R.id.todo_count, openIntent);
            views.setOnClickPendingIntent(R.id.todo_focus, openIntent);
            views.setOnClickPendingIntent(R.id.todo_empty, openIntent);

            PendingIntent refreshPi = PendingIntent.getBroadcast(
                context,
                2100 + id,
                new Intent(context, TodoWidget.class).setAction(ACTION_REFRESH),
                CompanionHttp.PENDING_FLAGS
            );
            views.setOnClickPendingIntent(R.id.btn_todo_refresh, refreshPi);

            views.removeAllViews(R.id.todo_rows);
            int shown = Math.min(MAX_TASKS, openTasks.size());
            if (shown == 0) {
                views.setViewVisibility(R.id.todo_empty, View.VISIBLE);
                String emptyMsg = hostUrl.isEmpty()
                    ? "Open app to sync tasks"
                    : (todo == null ? "Offline \u00b7 tap refresh" : "All tasks complete");
                views.setTextViewText(R.id.todo_empty, emptyMsg);
            } else {
                views.setViewVisibility(R.id.todo_empty, View.GONE);
                for (int i = 0; i < shown; i++) {
                    JSONObject task = openTasks.get(i);
                    int taskId = task.optInt("id", -1);
                    String text = task.optString("text", "");
                    RemoteViews row = new RemoteViews(context.getPackageName(), R.layout.widget_todo_row);
                    row.setTextViewText(R.id.todo_text, text);
                    if (taskId >= 0) {
                        Intent toggle = new Intent(context, TodoWidget.class)
                            .setAction(ACTION_TOGGLE_TASK)
                            .putExtra(EXTRA_TASK_ID, taskId);
                        PendingIntent togglePi = PendingIntent.getBroadcast(
                            context,
                            2200 + id * 20 + i,
                            toggle,
                            CompanionHttp.PENDING_FLAGS
                        );
                        row.setOnClickPendingIntent(R.id.todo_check, togglePi);
                        row.setOnClickPendingIntent(R.id.todo_row_root, togglePi);
                    }
                    views.addView(R.id.todo_rows, row);
                }
            }
            manager.updateAppWidget(id, views);
        }
    }

    private static String resolveFocus(JSONObject goals, String hostUrl) {
        if (goals == null) {
            return hostUrl.isEmpty() ? "Focus: Connect app to sync" : "Focus: Offline";
        }
        String direct = extractFocusValue(goals.opt("today_focus"));
        if (direct.isEmpty()) {
            direct = extractFocusValue(goals.opt("focus"));
        }
        if (!direct.isEmpty()) {
            return "Focus: " + direct;
        }
        JSONArray list = goals.optJSONArray("goals");
        if (list != null && list.length() > 0) {
            JSONObject top = list.optJSONObject(0);
            if (top != null) {
                String title = top.optString("title", "").trim();
                JSONArray steps = top.optJSONArray("steps");
                if (steps != null) {
                    for (int i = 0; i < steps.length(); i++) {
                        JSONObject step = steps.optJSONObject(i);
                        if (step != null && !step.optBoolean("done", false)) {
                            String stepText = step.optString("text", "").trim();
                            if (!stepText.isEmpty()) {
                                return title.isEmpty()
                                    ? "Focus: " + stepText
                                    : "Focus: " + title + " \u00b7 " + stepText;
                            }
                        }
                    }
                }
                if (!title.isEmpty()) {
                    return "Focus: " + title + " (" + top.optInt("progress_pct", 0) + "%)";
                }
            }
        }
        return "Focus: No active goal";
    }

    private static String extractFocusValue(Object raw) {
        if (raw instanceof String s) {
            return s.trim();
        }
        if (raw instanceof JSONObject obj) {
            String text = obj.optString("text", "").trim();
            if (!text.isEmpty()) {
                return text;
            }
            return obj.optString("title", "").trim();
        }
        return "";
    }
}
