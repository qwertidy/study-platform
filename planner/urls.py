from django.urls import path
from . import account_views, advice_views, copy_tasks, daily_views, document_views, manage_views, notice_split, notice_views, plan_views, reminders, study_ai_views, time_sentence_views, timer_views, timetable_views, views, web_views

urlpatterns = [path("", views.dashboard, name="dashboard"), path("courses/new/", views.add_course, name="add_course"), path("tasks/new/", views.task_form, name="add_task"), path("tasks/<int:pk>/", views.task_detail, name="task_detail"), path("tasks/<int:pk>/edit/", views.task_form, name="edit_task"), path("tasks/<int:pk>/delete/", manage_views.delete_task, name="delete_task"), path("tasks/<int:task_pk>/steps/new/", views.step_form, name="add_step"), path("tasks/<int:task_pk>/steps/<int:pk>/edit/", views.step_form, name="edit_step"), path("tasks/<int:task_pk>/steps/<int:pk>/delete/", manage_views.delete_step, name="delete_step"), path("time/", views.time_settings, name="time_settings"), path("time/availability/new/", views.availability_form, name="add_availability"), path("time/availability/<int:pk>/edit/", views.availability_form, name="edit_availability"), path("time/availability/<int:pk>/delete/", views.delete_availability, name="delete_availability"), path("time/busy/new/", views.busy_form, name="add_busy"), path("time/busy/<int:pk>/edit/", views.busy_form, name="edit_busy"), path("time/busy/<int:pk>/delete/", views.delete_busy, name="delete_busy"), path("schedule/preview/", views.schedule_preview, name="schedule_preview"), path("schedule/accept/", views.schedule_accept, name="schedule_accept"), path("schedule/", views.schedule_current, name="schedule_current")]
urlpatterns += [path("schedule/items/<int:pk>/edit/", views.schedule_item_edit, name="schedule_item_edit"), path("schedule/items/<int:pk>/delete/", views.schedule_item_delete, name="schedule_item_delete")]
urlpatterns += [path("schedule/items/new/", views.schedule_item_add, name="schedule_item_add")]
urlpatterns += [path("tasks/<int:pk>/ai-draft/", views.ai_step_draft, name="ai_step_draft")]
urlpatterns += [
    path("schedule/today/", views.today_time, name="today_time"),
    path("schedule/items/<int:item_pk>/log/", views.log_progress, name="log_schedule_item"),
    path("schedule/logs/<int:log_pk>/", views.log_progress, name="edit_log"),
    path("schedule/logs/<int:log_pk>/delete/", views.delete_log, name="delete_log"),
    path("tasks/<int:task_pk>/steps/<int:pk>/log/", views.log_progress, name="log_step"),
    path("tasks/<int:task_pk>/steps/<int:pk>/toggle/", views.toggle_step, name="toggle_step"),
    path("time/preferences/", views.planner_preference, name="planner_preference"),
]
urlpatterns += [
    path("courses/<int:pk>/", views.course_detail, name="course_detail"),
    path("courses/<int:pk>/delete/", views.delete_course, name="delete_course"),
    path("time/sentence/", time_sentence_views.time_sentence, name="time_sentence"),
    path("time/timetable/", timetable_views.import_timetable, name="import_timetable"),
    path("time/timetable/periods/", timetable_views.timetable_periods, name="timetable_periods"),
    path("time/recurring/new/", views.recurring_form, name="add_recurring"),
    path("time/recurring/<int:pk>/edit/", views.recurring_form, name="edit_recurring"),
    path("time/recurring/<int:pk>/delete/", views.delete_recurring, name="delete_recurring"),
]
urlpatterns += [
    path("tasks/import/", notice_views.import_task, name="import_task"),
    path("tasks/import/text/", notice_views.import_text, name="import_text"),
    path("tasks/import/<int:pk>/", notice_views.confirm_task_import, name="confirm_task_import"),
    path("tasks/import/<int:pk>/recognise/", notice_views.recognise_notice, name="recognise_task_import"),
    path("tasks/import/<int:pk>/image/", notice_views.notice_image, name="task_import_image"),
    path("tasks/import/<int:pk>/delete/", notice_views.delete_notice, name="delete_task_import"),
    path("ai-quality/", views.ai_quality, name="ai_quality"),
]
urlpatterns += [
    path("courses/<int:course_pk>/documents/new/", document_views.add_document, name="add_document"),
    path("courses/<int:course_pk>/search/", web_views.course_search, name="course_search"),
    path("courses/<int:course_pk>/helper/", study_ai_views.course_helper, name="course_helper"),
    path("tasks/<int:task_pk>/steps/<int:pk>/helper/", study_ai_views.step_helper, name="step_helper"),
    path("courses/<int:course_pk>/ask/", study_ai_views.ask_course, name="ask_course"),
    path("tasks/<int:task_pk>/steps/<int:pk>/quiz/", study_ai_views.step_quiz, name="step_quiz"),
    path("documents/<int:pk>/", document_views.document_status, name="document_status"),
    path("documents/<int:pk>/index/", document_views.index_document_view, name="index_document"),
    path("documents/<int:pk>/file/", document_views.document_file, name="document_file"),
    path("documents/<int:pk>/delete/", document_views.delete_document, name="delete_document"),
    path("tasks/<int:task_pk>/steps/<int:pk>/sources/", web_views.step_sources, name="step_sources"),
    path("tasks/<int:task_pk>/steps/<int:pk>/sources/add/", web_views.add_source, name="add_source"),
    path("sources/<int:pk>/delete/", document_views.delete_source, name="delete_source"),
]
urlpatterns += [
    path("tasks/", manage_views.task_list, name="task_list"),
    path("tasks/<int:pk>/pause/", manage_views.pause_task, name="pause_task"),
    path("tasks/<int:pk>/restore/", manage_views.restore_task, name="restore_task"),
    path("tasks/<int:task_pk>/steps/<int:pk>/pause/", manage_views.pause_step, name="pause_step"),
    path("tasks/<int:task_pk>/steps/<int:pk>/restore/", manage_views.restore_step, name="restore_step"),
    path("courses/<int:pk>/archive/", manage_views.archive_course, name="archive_course"),
    path("time/recurring/<int:rule_pk>/exceptions/new/", manage_views.exception_form, name="add_recurring_exception"),
    path("time/recurring/exceptions/<int:pk>/delete/", manage_views.delete_exception, name="delete_recurring_exception"),
    path("time/extra/new/", manage_views.extra_time_form, name="add_extra_time"),
    path("time/extra/<int:pk>/delete/", manage_views.delete_extra_time, name="delete_extra_time"),
    path("schedule/versions/", manage_views.schedule_versions, name="schedule_versions"),
    path("schedule/versions/<int:pk>/", plan_views.schedule_version, name="schedule_version"),
    path("schedule/versions/<int:pk>/restore/", plan_views.restore_version, name="restore_version"),
    path("schedule/items/<int:pk>/drag/", plan_views.drag_item, name="drag_item"),
]
urlpatterns += [
    path("tasks/<int:pk>/copy/", copy_tasks.copy_task, name="copy_task"),
    path("tasks/import/<int:pk>/split/", notice_split.split_notice, name="split_task_import"),
    path("schedule/preview/move/", views.move_preview, name="move_preview"),
    path("schedule/export/", plan_views.export_calendar, name="schedule_export"),
    path("reminders/", reminders.reminders, name="reminders"),
    path("timer/", timer_views.timer, name="timer"),
    path("timer/change/", timer_views.change_timer, name="change_timer"),
    path("schedule/items/<int:item_pk>/timer/", timer_views.start_timer, name="start_item_timer"),
    path("tasks/<int:task_pk>/steps/<int:pk>/timer/", timer_views.start_timer, name="start_step_timer"),
    path("account/", account_views.account, name="account"),
    path("account/export/", account_views.export_data, name="export_data"),
    path("account/restore/", account_views.restore_data, name="restore_data"),
    path("schedule/options/", advice_views.plan_options, name="plan_options"),
    path("schedule/review/", daily_views.schedule_review, name="schedule_review"),
    path("schedule/missed/skip/", daily_views.skip_missed, name="skip_missed"),
    path("tasks/<int:task_pk>/steps/<int:pk>/move/", daily_views.move_step, name="move_step"),
    path("tasks/<int:pk>/complete/", daily_views.complete_task, name="complete_task"),
]
