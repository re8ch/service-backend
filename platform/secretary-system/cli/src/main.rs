use reqwest::{blocking::Client, redirect::Policy, Url};
use serde_json::{json, Value};
use std::{env, fs, io::Read, process::ExitCode, time::Duration};

type Result<T> = std::result::Result<T, &'static str>;
const SCHEMA: &str = include_str!("../spec/openapi.json");
const MAX_RESPONSE: u64 = 4 * 1024 * 1024;
const HELP: &str = "Secretary evidence read client\n\nsecretary schema\nsecretary events [--after-seq N] [--limit 1..1000] [--incident-id ID]\nsecretary interaction --id ID\nsecretary topology\nsecretary discrepancies\n\nEnvironment: SECRETARY_URL (HTTPS base), SECRETARY_QUERY_TOKEN, optional SECRETARY_CA_FILE.\nOutput is private evidence. Reads do not send notifications or ACK incidents.\n";

struct Operation {
    id: &'static str,
    params: Vec<(&'static str, String)>,
    interaction: Option<String>,
}
fn parse(argv: Vec<String>) -> Result<Operation> {
    let mut args = argv.into_iter();
    let command = args.next().ok_or("invalid_arguments")?;
    let id = match command.as_str() {
        "events" => "secretary_list_events",
        "interaction" => "secretary_get_interaction",
        "topology" => "secretary_get_topology",
        "discrepancies" => "secretary_get_discrepancies",
        _ => return Err("invalid_arguments"),
    };
    let mut op = Operation {
        id,
        params: vec![],
        interaction: None,
    };
    let mut seen = std::collections::HashSet::new();
    while let Some(flag) = args.next() {
        if !seen.insert(flag.clone()) {
            return Err("duplicate_argument");
        }
        let value = args.next().ok_or("invalid_arguments")?;
        match (command.as_str(), flag.as_str()) {
            ("events", "--after-seq") => {
                let cursor: u64 = value.parse().map_err(|_| "invalid_cursor")?;
                if cursor > i64::MAX as u64 {
                    return Err("invalid_cursor");
                }
                op.params.push(("after_seq", cursor.to_string()));
            }
            ("events", "--limit") => {
                let limit: u64 = value.parse().map_err(|_| "invalid_limit")?;
                if !(1..=1000).contains(&limit) {
                    return Err("invalid_limit");
                }
                op.params.push(("limit", limit.to_string()));
            }
            ("events", "--incident-id") => {
                validate_id(&value)?;
                op.params.push(("incident_id", value));
            }
            ("interaction", "--id") => {
                validate_id(&value)?;
                op.interaction = Some(value);
            }
            _ => return Err("invalid_arguments"),
        }
    }
    if command == "interaction" && op.interaction.is_none() {
        return Err("missing_id");
    }
    Ok(op)
}
fn validate_id(id: &str) -> Result<()> {
    if id.is_empty()
        || id.len() > 256
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return Err("invalid_id");
    }
    Ok(())
}
fn request_url(op: &Operation) -> Result<Url> {
    let mut base = Url::parse(&env::var("SECRETARY_URL").map_err(|_| "missing_url")?)
        .map_err(|_| "invalid_url")?;
    if base.scheme() != "https"
        || base.host_str().is_none()
        || !base.username().is_empty()
        || base.password().is_some()
        || base.query().is_some()
        || base.fragment().is_some()
    {
        return Err("invalid_url");
    }
    let prefix = format!("{}/", base.path().trim_end_matches('/'));
    base.set_path(&prefix);
    // Resolve the operation path from the same exported OpenAPI contract as Scalar.
    let schema: Value = serde_json::from_str(SCHEMA).map_err(|_| "invalid_embedded_contract")?;
    let paths = schema["paths"]
        .as_object()
        .ok_or("invalid_embedded_contract")?;
    let (path, _) = paths
        .iter()
        .find(|(_, v)| v["get"]["operationId"] == op.id)
        .ok_or("invalid_embedded_contract")?;
    let path = path.replace("{interaction_id}", op.interaction.as_deref().unwrap_or(""));
    base.join(path.trim_start_matches('/'))
        .map_err(|_| "invalid_api_path")
}
fn run(op: Operation) -> Result<Value> {
    let url = request_url(&op)?;
    let token = env::var("SECRETARY_QUERY_TOKEN").map_err(|_| "missing_token")?;
    if token.is_empty() || token.bytes().any(|b| b <= 32 || b >= 127) {
        return Err("invalid_token");
    }
    let mut builder = Client::builder()
        .https_only(true)
        .redirect(Policy::none())
        .connect_timeout(Duration::from_secs(5))
        .timeout(Duration::from_secs(20));
    if let Ok(path) = env::var("SECRETARY_CA_FILE") {
        let pem = fs::read(path).map_err(|_| "ca_read_failed")?;
        builder = builder
            .add_root_certificate(reqwest::Certificate::from_pem(&pem).map_err(|_| "invalid_ca")?);
    }
    let client = builder
        .build()
        .map_err(|_| "client_initialization_failed")?;
    let response = client
        .get(url)
        .header("X-Secretary-Query-Token", token)
        .query(&op.params)
        .send()
        .map_err(|_| "transport_failed")?;
    match response.status().as_u16() {
        200 => (),
        401 | 403 => return Err("access_denied"),
        300..=399 => return Err("redirect_refused"),
        _ => return Err("upstream_http_failed"),
    }
    let mut body = vec![];
    response
        .take(MAX_RESPONSE + 1)
        .read_to_end(&mut body)
        .map_err(|_| "response_read_failed")?;
    if body.len() as u64 > MAX_RESPONSE {
        return Err("response_too_large");
    }
    let value: Value = serde_json::from_slice(&body).map_err(|_| "invalid_upstream_json")?;
    let valid = match op.id {
        "secretary_list_events" => {
            value["items"].is_array() && value["next_after_seq"].as_u64().is_some()
        }
        "secretary_get_interaction" => {
            value["interaction_id"].as_str() == op.interaction.as_deref()
                && value["observations"].is_array()
        }
        "secretary_get_topology" => value["declared"].is_array() && value["observed"].is_array(),
        "secretary_get_discrepancies" => value["items"].is_array(),
        _ => false,
    };
    if !valid {
        return Err("invalid_upstream_shape");
    }
    Ok(value)
}
fn main() -> ExitCode {
    let argv: Vec<_> = env::args().skip(1).collect();
    if argv == ["--help"] || argv == ["-h"] {
        print!("{HELP}");
        return ExitCode::SUCCESS;
    }
    if argv == ["--version"] {
        println!("secretary {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    if argv == ["schema"] {
        print!("{SCHEMA}");
        return ExitCode::SUCCESS;
    }
    match parse(argv).and_then(run) {
        Ok(value) => {
            println!("{value}");
            ExitCode::SUCCESS
        }
        Err(code) => {
            eprintln!("{}", json!({"status":"failed", "code":code}));
            ExitCode::FAILURE
        }
    }
}
