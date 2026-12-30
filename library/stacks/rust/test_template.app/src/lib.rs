#[derive(Debug, PartialEq)]
pub enum ReservationError {
    InsufficientStock,
}

pub fn reserve(available: u32, requested: u32) -> Result<u32, ReservationError> {
    if requested > available {
        return Err(ReservationError::InsufficientStock);
    }
    Ok(available - requested)
}

pub async fn reserve_async(available: u32, requested: u32) -> Result<u32, ReservationError> {
    reserve(available, requested)
}
