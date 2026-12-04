//! The factory's REST API, as you: with your sign-in (refreshed automatically) or your key.

use crate::config::{self, Settings, SignIn};
use crate::signin;
use serde_json::Value;
use std::cell::RefCell;
use std::time::Duration;

pub struct Client {
    base: String,
    key: Option<String>,
    sign_in: RefCell<Option<SignIn>>,
    agent: ureq::Agent,
}

enum Body<'a> {
    None,
    Json(&'a Value),
}

fn describe(e: ureq::Error) -> String {
    match e {
        ureq::Error::Status(code, resp) => {
            let body = resp.into_string().unwrap_or_default();
            let detail = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|v| {
                    v.get("detail").map(|d| d.as_str().map(str::to_string).unwrap_or(d.to_string()))
                })
                .unwrap_or(body);
            match code {
                401 => format!(
                    "not signed in or not allowed (401): {detail} -- run `distill-agent login`"
                ),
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
        Client {
            base: s.url.clone(),
            key: s.key.clone(),
            sign_in: RefCell::new(s.sign_in.clone()),
            agent,
        }
    }

    fn refresh(&self) -> Result<(), String> {
        let current = self.sign_in.borrow().clone();
        if let Some(s) = current {
            let fresh = signin::refresh(&s)?;
            config::save_sign_in(&self.base, &fresh)?;
            *self.sign_in.borrow_mut() = Some(fresh);
        }
        Ok(())
    }

    fn credential(&self) -> Option<String> {
        if let Some(k) = &self.key {
            return Some(k.clone());
        }
        if self.sign_in.borrow().as_ref().is_some_and(signin::expired) {
            let _ = self.refresh();
        }
        self.sign_in.borrow().as_ref().map(|s| s.access_token.clone())
    }

    #[allow(clippy::result_large_err)] // ureq's error carries the response; fine here
    fn send(
        &self,
        method: &str,
        path: &str,
        query: &[(&str, &str)],
        body: Body,
    ) -> Result<ureq::Response, String> {
        let attempt = |token: Option<String>| {
            let mut r = self.agent.request(method, &format!("{}{}", self.base, path));
            if let Some(t) = token {
                r = r.set("Authorization", &format!("Bearer {t}"));
            }
            for (k, v) in query {
                r = r.query(k, v);
            }
            match body {
                Body::None => r.call(),
                Body::Json(v) => r.send_json(v.clone()),
            }
        };
        match attempt(self.credential()) {
            // A sign-in token can be revoked or rotated elsewhere: refresh once and retry.
            Err(ureq::Error::Status(401, _))
                if self.key.is_none() && self.sign_in.borrow().is_some() =>
            {
                self.refresh()?;
                attempt(self.credential()).map_err(describe)
            }
            other => other.map_err(describe),
        }
    }

    pub fn get_json(&self, path: &str, query: &[(&str, &str)]) -> Result<Value, String> {
        self.send("GET", path, query, Body::None)?.into_json().map_err(|e| e.to_string())
    }

    pub fn get_text(&self, path: &str, query: &[(&str, &str)]) -> Result<String, String> {
        self.send("GET", path, query, Body::None)?.into_string().map_err(|e| e.to_string())
    }

    pub fn delete_json(&self, path: &str) -> Result<Value, String> {
        self.send("DELETE", path, &[], Body::None)?.into_json().map_err(|e| e.to_string())
    }

    pub fn post_json(&self, path: &str, body: &Value) -> Result<Value, String> {
        self.send("POST", path, &[], Body::Json(body))?.into_json().map_err(|e| e.to_string())
    }
}
