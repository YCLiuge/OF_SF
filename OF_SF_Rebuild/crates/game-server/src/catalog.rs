use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use std::path::PathBuf;
use tokio::io::AsyncReadExt;
pub struct Catalog(PathBuf);
impl Catalog{
    pub fn new()->Self{
        Self(std::env::var_os("OFSF_CONTENT_CATALOG").map(PathBuf::from).unwrap_or_else(||PathBuf::from("of-contracts-content.json")))
    }
    pub async fn page(&self,route:&str)->(u16,Value){
        let document=match tokio::fs::File::open(&self.0).await{
            Ok(f)=>{
                let mut bytes=Vec::new();
                if f.take(65537).read_to_end(&mut bytes).await.is_err()||bytes.len()>65536{return (503,json!({"error":"invalid_catalog"}))}
                let result:Result<Value,_>=serde_json::from_slice(bytes.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(&bytes));
                match result{Ok(v) if v["contract_version"]=="0.1.0"&&v["items"].as_array().is_some_and(|a|a.len()<=128)=>v,
                    _=>return (503,json!({"error":"invalid_catalog"}))}
            }
            Err(e) if e.kind()==std::io::ErrorKind::NotFound=>json!({"contract_version":"0.1.0","items":[]}),
            Err(_)=>return (503,json!({"error":"catalog_unavailable"})),
        };
        if route.ends_with("/realm"){
            let hash=Sha256::digest(serde_json::to_vec(&document).expect("JSON document"));
            (200,json!({"contract_id":"ofsf.extensions.v1","contract_version":"0.1.0","baseline":"ofsf.native",
                "client_profile":"ofsf.pc.native.v1","content_manifest":format!("{hash:x}"),"ruleset_revision":null,
                "capabilities":["content.catalog.v1"]}))
        }else{(200,document)}
    }
}
