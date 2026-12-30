use std::{error::Error, io};

use sample::error::ConfigError;

fn port(text: &str) -> Result<u16, ConfigError> {
    text.parse().map_err(|source| ConfigError::Invalid { key: "PORT", source })
}

fn read() -> Result<(), ConfigError> {
    Err(io::Error::new(io::ErrorKind::PermissionDenied, "secret path"))?
}

#[test]
fn keeps_the_cause_and_hides_it_from_the_message() {
    let error = read().unwrap_err();
    assert!(matches!(&error, ConfigError::Read(source) if source.kind() == io::ErrorKind::PermissionDenied));
    assert_eq!(error.to_string(), "could not read the configuration");
    assert_eq!(error.source().map(ToString::to_string), Some("secret path".to_owned()));
}

#[test]
fn names_the_key_of_a_wrong_or_missing_value() {
    let error = port("http").unwrap_err();
    assert_eq!(error.to_string(), "PORT is not a valid number");
    assert!(error.source().is_some());
    let error = ConfigError::Missing("PORT");
    assert_eq!(error.to_string(), "PORT is missing");
    assert!(error.source().is_none());
}
