# OPD2413_16.0.7.200(CN01) 的启动脚本

本目录只供构建 ROM 时使用。内核、AnyKernel3 和 LKM 均不应用这些更改。

## user 版本的调试脚本

实机缺少 `/product/etc/init.qcom.testscripts.sh` 和 `/vendor/bin/init.qti.ufs.debug.sh`。前者启动时出现 setexeccon 失败及 init 子进程 SIGABRT。另一次早期子进程退出可能与后者有关，尚未取得能关联 PID 的启动日志。PID 1 一直存活。

[补丁](OPD2413_16.0.7.200-missing-tests.patch) 删除两个无效调用和前者对应的服务声明，保留 qcom-post-boot 及其余启动项。仅在两个脚本都缺失、且下面的原件哈希都匹配时使用。若 ROM 构建系统会生成这些 rc，优先在生成规则中让调试项与脚本使用相同的打包条件。

在离线的 ROM 文件树根目录核对并预演，补丁路径用绝对路径。不要直接改挂载中的分区。

```sh
sha256sum -c <<'SUMS'
6d3d2ce4c9a7a63160111443bfead3f4261eb76408f33928b08bb2f9eacc9eaa  vendor/etc/init/hw/init.qcom.rc
a2fb0a6e80ec8f8eeff93de9f173d516b1af39ecb7739b117b3433d584e9d11c  vendor/etc/init/hw/init.qti.ufs.rc
SUMS
patch --dry-run --fuzz=0 -p1 < "$PATCH"
```

确认预演成功后，离线构建时用 `patch --fuzz=0 -p1 < "$PATCH"`，回退用 `patch -R --fuzz=0 -p1 < "$PATCH"`。按该 ROM 原有的签名和验证流程构建。启动后检查两条脚本的错误、init 子进程退出记录、qcom-post-boot 运行情况及 SELinux Enforcing 状态。

## IQHDC 请求

实机 vendor_cnd 持续等待 `vendor.qti.qhcp.IQHDC/default`。在已检查的 VINTF 和服务列表中没有找到该实例。service_contexts 中存在标签只说明访问控制配置。设备的 libwqe.so 有 QhdcWlanMetricHandler、qhdc_open 和 AServiceManager_waitForService，仓库中没有该库及服务端的构建源代码。

应在 ROM 工程确认本机型是否提供 QHDC。若需要，恢复同版服务、实例声明和启动规则。若该功能可选，优先在 Wi-Fi 版产品配置中不注册此度量处理器。共用二进制时，可在调用 qhdc_open 之前检查实例是否声明或已注册。下面的判断只适用于已确认 QHDC 可选的产品，需集成到客户端源码中。

```cpp
#include <android/binder_ibinder.h>
#include <android/binder_manager.h>

static bool shouldStartOptionalQhdc() {
    constexpr char instance[] = "vendor.qti.qhcp.IQHDC/default";
    if (AServiceManager_isDeclared(instance))
        return true;
    AIBinder *service = AServiceManager_checkService(instance);
    if (!service)
        return false;
    AIBinder_decStrong(service);
    return true;
}
```

返回 false 时跳过该处理器的初始化并继续其余网络功能，避免把缺席当成每秒重试的错误。已声明但未启动的实例仍需检查服务端。验证时检查十分钟的 servicemanager 和 init 日志、CNE 进程状态、Wi-Fi 重连及吞吐。无需全局禁用 CNE、修改 Binder 或放宽 SELinux。
