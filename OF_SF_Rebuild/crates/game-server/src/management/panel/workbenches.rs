use super::super::identity::Principal;
use serde_json::{json, Value};

enum Access {
    Operations(&'static [&'static str]),
    Any(&'static [&'static str]),
    Root,
    Authenticated,
}

struct Workbench {
    id: &'static str,
    title: &'static str,
    group: &'static str,
    description: &'static str,
    access: Access,
}

const fn view(
    id: &'static str,
    title: &'static str,
    group: &'static str,
    description: &'static str,
    access: Access,
) -> Workbench {
    Workbench {
        id,
        title,
        group,
        description,
        access,
    }
}

const MONITOR: &str = "监控与治理";
const WORLD: &str = "世界与排期";
const OPERATIONS: &str = "运营与系统";
use Access::{Any, Authenticated, Operations, Root};

const WORKBENCHES: &[Workbench] = &[
    view(
        "overview",
        "运行总览",
        MONITOR,
        "运行指标、在线人数和世界状态",
        Operations(&["realm.telemetry"]),
    ),
    view(
        "players",
        "玩家与权限",
        MONITOR,
        "查找玩家、维护账号与角色、管理 GM",
        Any(&["accounts.list", "accounts.find", "gm.list"]),
    ),
    view(
        "moderation",
        "社区内容审核",
        MONITOR,
        "处理玩家举报与照片",
        Operations(&[
            "reports.list",
            "reports.resolve",
            "photos.list",
            "photos.withdraw",
        ]),
    ),
    view(
        "gacha",
        "招募卡池工作台",
        WORLD,
        "查看和调整招募卡池",
        Operations(&["gacha.catalog", "gacha.get", "gacha.set", "gacha.enable"]),
    ),
    view(
        "events",
        "活动排期工作台",
        WORLD,
        "管理活动时间与奖励",
        Operations(&["events.catalog", "events.get", "events.set"]),
    ),
    view(
        "world",
        "舞台与祈愿树",
        WORLD,
        "设置广场、祈愿树与烟花",
        Operations(&[
            "plaza.catalog",
            "plaza.get",
            "plaza.set",
            "blessings.catalog",
            "blessings.get",
            "blessings.set",
            "fireworks.get",
            "fireworks.set",
        ]),
    ),
    view(
        "rewards",
        "邮件与兑换码",
        OPERATIONS,
        "投递邮件、发行兑换码与查看记录",
        Operations(&[
            "mail.send",
            "mail.list",
            "codes.issue",
            "codes.list",
            "codes.withdraw",
            "rewards.catalog",
            "accounts.find",
        ]),
    ),
    view(
        "notices",
        "公告与版本分发",
        OPERATIONS,
        "发布公告、维护版本与下载信息",
        Operations(&[
            "maintenance.list",
            "notice.publish",
            "notice.edit",
            "notice.withdraw",
            "release.publish",
            "release.withdraw",
        ]),
    ),
    view(
        "operators",
        "管理员权限",
        OPERATIONS,
        "管理运维账号及授权",
        Root,
    ),
    view(
        "granted",
        "管理操作目录",
        OPERATIONS,
        "查询或执行当前账号获授权的区服操作",
        Authenticated,
    ),
    view(
        "settings",
        "区服参数与维护",
        OPERATIONS,
        "维护规则、连接上限和资源版本",
        Root,
    ),
];

pub(in crate::management) fn workbenches(user: &Principal) -> Value {
    let views: Vec<_> = WORKBENCHES.iter().filter(|view| match view.access {
        Operations(required) => required.iter().all(|name| user.can(name)),
        Any(required) => required.iter().any(|name| user.can(name)),
        Root => user.root,
        Authenticated => true,
    }).map(|view| json!({"id":view.id,"title":view.title,"group":view.group,"description":view.description})).collect();
    json!({"version":1, "workbenches":views})
}
