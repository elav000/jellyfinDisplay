use image::{RgbaImage, imageops::FilterType};
use slint::{Image, Rgba8Pixel, SharedPixelBuffer};

/// Fit and mask a cover once when its art, size, or style changes.
pub fn styled(source: &RgbaImage, size: u32, contain: bool, radius: f32, edge: f32) -> Image {
    let source = image::DynamicImage::ImageRgba8(source.clone());
    let fitted = if contain {
        source.resize(size, size, FilterType::Triangle)
    } else {
        source.resize_to_fill(size, size, FilterType::Triangle)
    };
    let mut pixels = fitted.into_rgba8();
    let half_width = pixels.width() as f32 / 2.0;
    let half_height = pixels.height() as f32 / 2.0;
    let radius = radius.min(half_width).min(half_height);
    for (x, y, pixel) in pixels.enumerate_pixels_mut() {
        let dx = (x as f32 + 0.5 - half_width).abs() - (half_width - radius);
        let dy = (y as f32 + 0.5 - half_height).abs() - (half_height - radius);
        let distance = dx.max(0.0).hypot(dy.max(0.0)) + dx.max(dy).min(0.0) - radius;
        let alpha = ((0.5 - distance) / edge.max(1.0)).clamp(0.0, 1.0);
        pixel.0[3] = (f32::from(pixel.0[3]) * alpha).round() as u8;
    }
    let buffer = SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(
        pixels.as_raw(),
        pixels.width(),
        pixels.height(),
    );
    Image::from_rgba8(buffer)
}
