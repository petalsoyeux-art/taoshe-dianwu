app_name = "taoshe_sop"
app_title = "陶舍岗位 SOP"
app_publisher = "陶舍酒店"
app_description = "岗位任务、照片审核与绩效"
app_email = "sop@localhost"
app_license = "Proprietary"
required_apps = ["hrms"]

after_install = "taoshe_sop.install.ensure_schema"
after_migrate = "taoshe_sop.install.ensure_schema"
doc_events = {
    "Taoshe Staff": {"before_validate": "taoshe_sop.install.normalize_staff"},
}
scheduler_events = {"cron": {
    "*/5 * * * *": ["taoshe_sop.api.dispatch_job"],
    "*/15 * * * *": ["taoshe_sop.photo_retention.purge_expired_photos"],
}}
