//! The factory's REST API, with this agent's key.

use crate::config::Settings;
use serde_json::Value;
use std::time::Duration;

pub struct Client {
    base: String,
    key: Option<String>,
    agent: ureq::Agent,
}

fn describe(e: ureq::Error) -> String {
    match e {
        ureq::Error::Status(code, resp) => {
            let body = resp.into_string().unwrap_or_default();
            let detail = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|v| v.get("detail").map(|d| d.as_str().map(str::to_string).unwrap_or(d.to_string())))
                .unwrap_or(body);
            match code {
                401 => format!("the factory refused the key (401): {detail}"),
                _ => format!("the factory answered {code}: {detail}"),
            }
        }
        ureq::Error::Transport(t) => format!("cannot reach the factory: {t}"),
    }
}

impl Client {
    pub fn new(s: &Settings) -> Self {
        let agent = ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(10))
            .timeout(Duration::from_secs(300))
            .user_agent(concat!("distill-agent/", env!("CARGO_PKG_VERSION")))
            .build();
        Client { base: s.url.clone(), key: s.key.clone(), agent }
    }

    fn request(&self, method: &str, path: &str) -> ureq::Request {
        let r = self.agent.request(method, &format!("{}{}", self.base, path));
        match &self.key {
            Some(k) => r.set("Authorization", &format!("Bearer {k}")),
            None => r,
        }
    }

    pub fn get_json(&self, path: &str, query: &[(&str, &str)]) -> Result<Value, String> {
        let mut r = self.request("GET", path);
        for (k, v) in query {
            r = r.query(k, v);
        }
        r.call().map_err(describe)?.into_json().map_err(|e| e.to_string())
    }

    pub fn get_text(&self, path: &str, query: &[(&str, &str)]) -> Result<String, String> {
        let mut r = self.request("GET", path);
        for (k, v) in query {
            r = r.query(k, v);
        }
        r.call().map_err(describe)?.into_string().map_err(|e| e.to_string())
    }

    pub fn delete_json(&self, path: &str) -> Result<Value, String> {
        self.request("DELETE", path).call().map_err(describe)?.into_json().map_err(|e| e.to_string())
    }

    pub fn post_json(&self, path: &str, body: &Value) -> Result<Value, String> {
        self.request("POST", path)
            .send_json(body.clone())
            .map_err(describe)?
            .into_json()
            .map_err(|e| e.to_string())
    }
}
