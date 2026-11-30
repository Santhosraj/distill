//! `distill-agent login` without a key: sign in through the browser (OAuth 2.1, PKCE,
//! loopback redirect -- RFC 8252), the way desktop apps do.
//!
//! The factory is the authorization server; it sends the person to their company or
//! personal account and back. This program registers itself (dynamic client registration),
//! receives the code on a one-time port on 127.0.0.1, exchanges it, and keeps the tokens in
//! ~/.distill/agent.json, refreshing them as they expire. No key is ever shown or typed.

use crate::config::SignIn;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

fn random(n: usize) -> Result<String, String> {
    let mut buf = vec![0u8; n];
    getrandom::getrandom(&mut buf).map_err(|e| format!("no secure randomness: {e}"))?;
    Ok(URL_SAFE_NO_PAD.encode(buf))
}

pub fn challenge(verifier: &str) -> String {
    URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()))
}

pub fn enc(s: &str) -> String {
    s.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

fn dec(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => { out.push(b' '); i += 1; }
            b'%' if i + 2 < bytes.len() => {
                match u8::from_str_radix(&s[i + 1..i + 3], 16) {
                    Ok(v) => { out.push(v); i += 3; }
                    Err(_) => { out.push(b'%'); i += 1; }
                }
            }
            b => { out.push(b); i += 1; }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn query_param(query: &str, name: &str) -> Option<String> {
    query.split('&').find_map(|kv| {
        let (k, v) = kv.split_once('=')?;
        (k == name).then(|| dec(v))
    })
}

fn agent() -> ureq::Agent {
    ureq::AgentBuilder::new().timeout(Duration::from_secs(30)).build()
}

fn token_from(v: &Value, client_id: &str, endpoint: &str, who: Option<String>) -> Result<SignIn, String> {
    let access = v["access_token"].as_str().ok_or("the factory did not return a token")?;
    Ok(SignIn {
        client_id: client_id.into(),
        token_endpoint: endpoint.into(),
        access_token: access.into(),
        refresh_token: v["refresh_token"].as_str().map(str::to_string),
        expires_at: now() + v["expires_in"].as_u64().unwrap_or(3600),
        who,
    })
}

fn open_browser(url: &str) {
    let _ = if cfg!(windows) {
        std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", url]).spawn()
    } else if cfg!(target_os = "macos") {
        std::process::Command::new("open").arg(url).spawn()
    } else {
        std::process::Command::new("xdg-open").arg(url).spawn()
    };
}

pub fn login(base: &str, browser: bool) -> Result<SignIn, String> {
    let http = agent();
    let meta: Value = http
        .get(&format!("{base}/.well-known/oauth-authorization-server"))
        .call()
        .map_err(|_| format!("{base} does not offer sign-in (no OAuth metadata); use --key"))?
        .into_json()
        .map_err(|e| e.to_string())?;
    let (authorize, token, register) = (
        meta["authorization_endpoint"].as_str().ok_or("no authorization endpoint")?.to_string(),
        meta["token_endpoint"].as_str().ok_or("no token endpoint")?.to_string(),
        meta["registration_endpoint"].as_str().ok_or("the factory does not accept new clients")?.to_string(),
    );
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    let port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let redirect = format!("http://127.0.0.1:{port}/callback");
    let reg: Value = http
        .post(&register)
        .send_json(json!({ "redirect_uris": [redirect], "token_endpoint_auth_method": "none",
                           "grant_types": ["authorization_code", "refresh_token"],
                           "response_types": ["code"], "client_name": "distill-agent" }))
        .map_err(|e| format!("registration failed: {e}"))?
        .into_json()
        .map_err(|e| e.to_string())?;
    let client_id = reg["client_id"].as_str().ok_or("registration returned no client id")?.to_string();
    let verifier = random(48)?;
    let state = random(18)?;
    let resource = format!("{base}/mcp");
    let url = format!(
        "{authorize}?response_type=code&client_id={}&redirect_uri={}&code_challenge={}&code_challenge_method=S256&state={}&scope=distill&resource={}",
        enc(&client_id), enc(&redirect), challenge(&verifier), enc(&state), enc(&resource));
    if browser {
        eprintln!("Opening your browser to sign in. If it does not open, visit:\n\n  {url}\n");
        open_browser(&url);
    } else {
        eprintln!("Open this link in a browser to sign in:\n\n  {url}\n");
    }

    listener.set_nonblocking(false).ok();
    let (mut stream, _) = listener.accept().map_err(|e| e.to_string())?;
    let mut line = String::new();
    BufReader::new(&stream).read_line(&mut line).map_err(|e| e.to_string())?;
    let path = line.split_whitespace().nth(1).unwrap_or("");
    let query = path.split_once('?').map(|(_, q)| q).unwrap_or("");
    let ok = query_param(query, "state").as_deref() == Some(state.as_str());
    let code = query_param(query, "code");
    let msg = if ok && code.is_some() { "Signed in. You can close this tab." } else { "Sign-in failed. You can close this tab." };
    let body = format!("<!doctype html><meta charset=utf-8><title>distill</title><body style=\"font:16px system-ui;margin:20vh auto;max-width:420px\"><h2>{msg}</h2></body>");
    let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
    if !ok {
        return Err("the sign-in response did not match this request".into());
    }
    let code = code.ok_or_else(|| {
        query_param(query, "error_description").or_else(|| query_param(query, "error"))
            .unwrap_or_else(|| "no code returned".into())
    })?;
    let v: Value = http
        .post(&token)
        .send_form(&[("grant_type", "authorization_code"), ("code", &code), ("redirect_uri", &redirect),
                     ("client_id", &client_id), ("code_verifier", &verifier), ("resource", &resource)])
        .map_err(|e| format!("token exchange failed: {e}"))?
        .into_json()
        .map_err(|e| e.to_string())?;
    token_from(&v, &client_id, &token, None)
}

pub fn refresh(s: &SignIn) -> Result<SignIn, String> {
    let rt = s.refresh_token.as_deref().ok_or("sign-in expired; run `distill-agent login`")?;
    let v: Value = agent()
        .post(&s.token_endpoint)
        .send_form(&[("grant_type", "refresh_token"), ("refresh_token", rt), ("client_id", &s.client_id)])
        .map_err(|_| "sign-in expired; run `distill-agent login`".to_string())?
        .into_json()
        .map_err(|e| e.to_string())?;
    token_from(&v, &s.client_id, &s.token_endpoint, s.who.clone())
}

pub fn expired(s: &SignIn) -> bool {
    now() + 30 >= s.expires_at
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pkce_challenge_matches_rfc7636_example() {
        // RFC 7636 appendix B.
        assert_eq!(challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
                   "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
    }

    #[test]
    fn url_encoding_round_trips() {
        let s = "http://127.0.0.1:5555/callback?x=1&y=a b";
        assert_eq!(query_param(&format!("u={}&z=2", enc(s)), "u").as_deref(), Some(s));
        assert_eq!(query_param("code=abc%2Fd&state=s", "code").as_deref(), Some("abc/d"));
        assert_eq!(query_param("a=1", "b"), None);
    }
}
