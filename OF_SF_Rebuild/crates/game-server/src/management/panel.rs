//! Original OF_SF_Manager assets; schema discovery controls available operations.
macro_rules! asset {
    ($file:literal, $mime:literal) => {
        Some((
            $mime,
            include_bytes!(concat!("../../content/manager/", $file)).as_slice(),
        ))
    };
}
pub(super) fn get(path: &str) -> Option<(&'static str, &'static [u8])> {
    match path {
        "/admin/" | "/admin/index.html" => asset!("index.html", "text/html; charset=utf-8"),
        "/admin/api.js" => asset!("api.js", "text/javascript"),
        "/admin/console.js" => asset!("console.js", "text/javascript"),
        "/admin/editors.js" => asset!("editors.js", "text/javascript"),
        "/admin/gacha.js" => asset!("gacha.js", "text/javascript"),
        "/admin/mail_editor.js" => asset!("mail_editor.js", "text/javascript"),
        "/admin/operators.js" => asset!("operators.js", "text/javascript"),
        "/admin/overview.js" => asset!("overview.js", "text/javascript"),
        "/admin/players.js" => asset!("players.js", "text/javascript"),
        "/admin/results.js" => asset!("results.js", "text/javascript"),
        "/admin/reward_picker.js" => asset!("reward_picker.js", "text/javascript"),
        "/admin/console.css" => asset!("console.css", "text/css"),
        "/admin/forms.css" => asset!("forms.css", "text/css"),
        "/admin/gacha.css" => asset!("gacha.css", "text/css"),
        "/admin/manager.css" => asset!("manager.css", "text/css"),
        "/admin/favicon.svg" => asset!("favicon.svg", "image/svg+xml"),
        "/admin/morning_e86a1c543e13.webp" => asset!("morning_e86a1c543e13.webp", "image/webp"),
        _ => None,
    }
}
