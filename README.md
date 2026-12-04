# 陶舍店务

陶舍酒店员工使用的微信小程序，覆盖岗位任务、每日巡查、整改工单、审批、排班和员工管理。

- [小程序工程](miniprogram/)使用微信开发者工具打开。[配置和联调说明](miniprogram/README.md)
- [Frappe 后台](frappe-app/)提供员工账号、任务接口、数据库模型和后台调度。部署时需安装 Frappe HR。
- [自动化测试](frappe-app/tests/)使用本地生成的测试数据。正式域名和小程序 AppID 由发布环境配置。

在仓库根目录运行测试。Python 需 3.10 或更高版本。

```sh
python3 -m pip install pypinyin==0.55.0
PYTHONPATH=frappe-app:frappe-app/tests python3 -m unittest discover -s frappe-app/tests
node --test frappe-app/tests/test_miniprogram_sync.mjs frappe-app/tests/test_photo_location_web.mjs
```
