# SmartService

只管理明确登记的 systemd user unit 或已部署 rootless Compose 标签容器。恢复需 service_restart，受冷却/每小时次数约束；先复核身份与状态，执行后再次健康检查。HTTP/TCP 另需 network，日志正文另需 read_content。

Compose 需 compose_file、compose_project、service、docker_host，socket 限当前用户 `/run/user/UID` 且 daemon 必须证明 rootless。宿主窄接口只对精确标签关联的已有 container ID start/stop/restart，不开放 socket，不执行 up/build/exec，不创建未知服务。`mach plugin schema smart-service` 查看 Schema；缺依赖或状态未知即阻断，取消不承诺撤销已提交动作。
