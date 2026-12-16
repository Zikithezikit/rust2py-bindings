//! # shapes
//!
//! Every kind of item the tool has to deal with, in one small crate.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fmt;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Has the name of one of our own classes.
#[derive(Default)]
pub struct RustError {
    pub code: u8,
}

/// How many corners a square has.
pub const CORNERS: u8 = 4;
pub const GREETING: &str = "hello";

/// A point. Tricky docs: """ \ \" {braces} \u{1F600} 😀
///
/// # Examples
///
/// ```
/// let hidden = "code samples are for Rust";
/// ```
#[derive(Clone, Debug, Default, PartialEq, PartialOrd)]
pub struct Point {
    /// Distance to the right.
    pub x: f64,
    pub y: f64,
    /// A keyword in Python.
    pub lambda: Option<i32>,
    /// A keyword in Rust.
    pub r#type: String,
}

impl Point {
    pub const ORIGIN: Point = Point { x: 0.0, y: 0.0, lambda: None, r#type: String::new() };

    /// Moves the point and hands it back.
    pub fn shift(&mut self, dx: f64, dy: f64) -> &mut Self {
        self.x += dx;
        self.y += dy;
        self
    }

    pub fn into_pair(self) -> (f64, f64) {
        (self.x, self.y)
    }

    pub fn copy_from(&mut self, other: &Point) {
        *self = other.clone();
    }

    pub fn drain_into(&mut self, other: &mut Point) {
        other.x += self.x;
        self.x = 0.0;
    }

    /// Named like a Python type, next to methods that return that type.
    pub fn str(&self) -> &str {
        &self.r#type
    }

    pub fn label(&self, prefix: &str, suffix: Option<&str>) -> String {
        format!("{prefix}{}{}", self.r#type, suffix.unwrap_or(""))
    }

    pub fn x_mut(&mut self) -> &mut f64 {
        &mut self.x
    }
}

/// Returns itself in one method and something else in another.
#[derive(Clone, Default)]
pub struct Node {
    pub name: String,
    children: Vec<Node>,
}

impl Node {
    pub fn add(&mut self, name: &str) -> &mut Self {
        self.children.push(Node { name: name.to_string(), children: Vec::new() });
        self
    }

    pub fn last(&mut self) -> &mut Node {
        match self.children.len() {
            0 => self,
            n => self.children[n - 1].last(),
        }
    }

    pub fn leaked() -> &'static mut Self {
        Box::leak(Box::default())
    }
}

/// No fields, no copies.
pub struct Counter {
    count: u32,
}

impl Counter {
    pub fn new(start: u32) -> Self {
        Counter { count: start }
    }

    pub fn consume(self) -> u32 {
        self.count
    }

    pub fn peek(&self) -> u32 {
        self.count
    }
}

impl Iterator for Counter {
    type Item = u32;

    fn next(&mut self) -> Option<u32> {
        self.count = self.count.checked_sub(1)?;
        Some(self.count)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Level {
    Low,
    None,
    High,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Shape {
    Empty,
    Circle(f64),
    Box { width: f64, height: f64 },
}

impl Shape {
    pub fn area(&self) -> f64 {
        match self {
            Shape::Empty => 0.0,
            Shape::Circle(r) => 3.0 * r * r,
            Shape::Box { width, height } => width * height,
        }
    }
}

#[derive(Debug)]
pub enum ShapeError {
    Negative(f64),
}

impl fmt::Display for ShapeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let ShapeError::Negative(size) = self;
        write!(f, "size {size} is negative")
    }
}

impl std::error::Error for ShapeError {}

impl std::str::FromStr for Level {
    type Err = ();

    fn from_str(text: &str) -> Result<Self, ()> {
        match text {
            "low" => Ok(Level::Low),
            "high" => Ok(Level::High),
            _ => Err(()),
        }
    }
}

pub fn circle(radius: f64) -> Result<Shape, ShapeError> {
    if radius < 0.0 {
        return Err(ShapeError::Negative(radius));
    }
    Ok(Shape::Circle(radius))
}

/// Says more than its message.
#[derive(Debug)]
pub struct LimitError {
    pub limit: u32,
}

pub fn limited(size: u32) -> Result<u32, LimitError> {
    if size > 9 { Err(LimitError { limit: 9 }) } else { Ok(size) }
}

/// Can't move between threads, so it can't become a class.
#[derive(Debug)]
pub enum Tangled {
    Knot(Rc<u8>),
}

pub fn untie(strings: u8) -> Result<u8, Tangled> {
    Err(Tangled::Knot(Rc::new(strings)))
}

/// Only ever inside of another error, so Python never gets one.
#[derive(Debug)]
pub enum HiddenError {
    Empty,
}

impl fmt::Display for HiddenError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("the file is empty")
    }
}

impl std::error::Error for HiddenError {}

/// Wraps other errors, with and without telling Rust about it.
#[derive(Debug)]
pub enum LoadError {
    Io(std::io::Error),
    Shape { place: u8, why: ShapeError },
    Hidden(HiddenError),
    Number(std::num::ParseFloatError),
    Nested(Box<LoadError>),
}

impl fmt::Display for LoadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("can't load the shape")
    }
}

impl std::error::Error for LoadError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            LoadError::Number(error) => Some(error),
            LoadError::Nested(error) => Some(&**error),
            _ => None,
        }
    }
}

pub fn load(path: &Path, nested: u8) -> Result<Shape, LoadError> {
    if nested > 0 {
        return load(path, nested - 1).map_err(|error| LoadError::Nested(Box::new(error)));
    }
    let text = std::fs::read_to_string(path).map_err(LoadError::Io)?;
    if text.is_empty() {
        return Err(LoadError::Hidden(HiddenError::Empty));
    }
    let radius = text.parse().map_err(LoadError::Number)?;
    circle(radius).map_err(|why| LoadError::Shape { place: 1, why })
}

/// Not an error as Rust sees it, and still it holds one.
#[derive(Debug)]
pub enum Trouble {
    Disk(std::io::Error),
}

pub fn open(path: &Path) -> Result<String, Trouble> {
    std::fs::read_to_string(path).map_err(Trouble::Disk)
}

/// Any error at all, the way many crates pass them on.
pub fn open_boxed(path: &Path) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    Ok(std::fs::read_to_string(path)?)
}

pub fn load_boxed(path: &Path) -> Result<Shape, Box<LoadError>> {
    load(path, 0).map_err(Box::new)
}

/// Errors that Python can't hold. They still have a kind.
#[derive(Debug)]
pub enum Refused<'a> {
    Word(&'a str),
}

pub fn refuse(word: &str) -> Result<u8, Refused<'_>> {
    Err(Refused::Word(word))
}

#[derive(Debug)]
pub enum Failure<T> {
    Odd(T),
}

pub fn fail(code: u8) -> Result<u8, Failure<u8>> {
    Err(Failure::Odd(code))
}

/// Has a name for one of its forms, which is then a class.
pub type CodeFailure = Failure<u8>;

/// The documentation has a variant that the build hasn't.
#[derive(Debug)]
pub enum Patchy {
    Always,
    #[cfg(doc)]
    Documented,
}

pub fn patch() -> Result<u8, Patchy> {
    Err(Patchy::Always)
}

/// Only a function that the build hasn't got reports this one.
#[derive(Debug)]
pub enum Unheard {
    Silent,
}

#[cfg(doc)]
pub fn whisper() -> Result<u8, Unheard> {
    Err(Unheard::Silent)
}

/// Borrows, and one of its forms has a name.
#[derive(Debug)]
pub enum Quoted<T> {
    Word(T),
}

pub type Motto = Quoted<&'static str>;

pub fn quote(word: &str) -> Result<u8, Quoted<&str>> {
    Err(Quoted::Word(word))
}

/// Asks more of its parameter than a line of its own could say.
#[derive(Debug)]
pub enum Picky<T: Copy> {
    Fussy(T),
}

pub fn fuss(code: u8) -> Result<u8, Picky<u8>> {
    Err(Picky::Fussy(code))
}

pub fn fuss_twice(code: u8) -> Result<u8, Failure<Picky<u8>>> {
    Err(Failure::Odd(Picky::Fussy(code)))
}

pub fn complain(text: &str) -> Result<u8, Box<str>> {
    Err(text.into())
}

pub fn total_area(shapes: &[Shape]) -> f64 {
    shapes.iter().map(Shape::area).sum()
}

pub fn split(shapes: Vec<Shape>) -> (Vec<Shape>, Option<Shape>) {
    let last = shapes.last().cloned();
    (shapes, last)
}

/// A bug that Rust turns into a panic.
pub fn divide(a: i32, b: i32) -> i32 {
    a / b
}

pub fn read_text(path: impl AsRef<Path>) -> std::io::Result<String> {
    std::fs::read_to_string(path)
}

pub fn containers(
    words: Vec<String>,
    ages: HashMap<String, u32>,
    flags: HashSet<u8>,
) -> BTreeMap<String, Vec<u32>> {
    let sum = ages.values().sum::<u32>() + flags.len() as u32;
    words.into_iter().map(|word| (word, vec![sum])).collect()
}

pub fn joined<I, S>(parts: I, separator: &str) -> String
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let parts: Vec<String> = parts.into_iter().map(|p| p.as_ref().to_owned()).collect();
    parts.join(separator)
}

pub fn shout(text: &str) -> Cow<'_, str> {
    Cow::Owned(text.to_uppercase())
}

pub fn twice(wait: Duration) -> Duration {
    wait * 2
}

/// Longer than Python can say.
pub fn forever() -> Duration {
    Duration::MAX
}

/// Python's own conversion of this would panic.
pub fn moon_landing() -> SystemTime {
    UNIX_EPOCH - Duration::from_secs(14_182_940)
}

pub fn next_day(time: SystemTime) -> SystemTime {
    time + Duration::from_secs(86_400)
}

pub fn half(size: f32, more: &[f32], pair: [f32; 2]) -> f32 {
    (size + more.iter().sum::<f32>() + pair[0] + pair[1]) / 2.0
}

/// Give back a part of what they were given.
pub fn trim(numbers: &[f32]) -> &[f32] {
    &numbers[..numbers.len().min(2)]
}

pub fn pick<'a>(first: Option<&'a f32>, both: Option<&'a (f32, f32)>) -> Option<&'a f32> {
    first.or(both.map(|both| &both.1))
}

pub fn tail(bytes: &[u8; 4]) -> &[u8] {
    &bytes[2..]
}

pub fn unbox(number: Box<Option<&f32>>) -> f32 {
    number.copied().unwrap_or(0.0)
}

pub fn count(words: Option<&[&str]>, shapes: Option<&[Shape]>) -> usize {
    words.map_or(0, <[&str]>::len) + shapes.map_or(0, <[Shape]>::len)
}

/// Small floats wherever they can hide.
pub fn hidden(
    pair: (f32, u8),
    by_name: HashMap<String, f32>,
    maybe: Option<(f32, f32)>,
    rows: Vec<Vec<f32>>,
) -> f32 {
    let rest = maybe.map_or(0.0, |(a, b)| a + b);
    pair.0 + by_name.values().sum::<f32>() + rest + rows.concat().iter().sum::<f32>()
}

/// References that can be left out.
pub fn optional(one: Option<&f32>, many: Option<&[f32]>, at: Option<&Path>) -> usize {
    one.iter().count() + many.map_or(0, <[f32]>::len) + at.iter().count()
}

pub fn parent(path: PathBuf) -> Option<PathBuf> {
    path.parent().map(Path::to_path_buf)
}

pub fn sum_key(key: [u8; 4], weights: &[u32; 2]) -> u32 {
    key.iter().map(|b| *b as u32).sum::<u32>() * weights[0] + weights[1]
}

pub fn compare(a: i64, b: i64) -> std::cmp::Ordering {
    a.cmp(&b)
}

/// Named like a Python type.
pub fn list(count: u8) -> Vec<u8> {
    vec![1; count as usize]
}

pub trait Louder {
    /// Adds an exclamation mark.
    fn louder(&self) -> String;
}

impl Louder for str {
    fn louder(&self) -> String {
        format!("{self}!")
    }
}

impl Louder for Level {
    fn louder(&self) -> String {
        format!("{self:?}!")
    }
}

/// Only its aliases can be used: they say what `T` is.
#[derive(Clone, Debug)]
pub struct Stack<T> {
    items: Vec<T>,
}

impl<T: Clone> Stack<T> {
    pub fn new() -> Self {
        Stack { items: Vec::new() }
    }

    pub fn push(&mut self, item: T) {
        self.items.push(item);
    }

    pub fn pop(&mut self) -> Option<T> {
        self.items.pop()
    }
}

impl Stack<u32> {
    pub fn sum(&self) -> u32 {
        self.items.iter().sum()
    }
}

pub type NumberStack = Stack<u32>;
pub type WordStack = Stack<String>;

pub mod deep {
    /// Has the same name as another class.
    #[derive(Debug)]
    pub struct Point(pub i8);

    pub fn make() -> Point {
        Point(7)
    }

    pub mod deeper {
        pub fn depth() -> u8 {
            2
        }
    }
}

// Everything from here on has to be left out.

pub struct View<'a> {
    pub text: &'a str,
}

pub fn view(text: &str) -> View<'_> {
    View { text }
}

/// Can't move between threads.
pub struct Shared {
    pub value: Rc<u8>,
}

impl Shared {
    pub fn new() -> Self {
        Shared { value: Rc::new(1) }
    }
}

pub fn unwrap_shared(shared: &Shared) -> u8 {
    *shared.value
}

/// # Safety
/// The pointer must be valid.
pub unsafe fn peek(pointer: *const u8) -> u8 {
    unsafe { *pointer }
}

pub async fn later() -> u8 {
    1
}

pub fn apply(call: impl Fn(u8) -> u8) -> u8 {
    call(1)
}

pub fn largest<T: PartialOrd + Copy>(items: &[T]) -> T {
    items[0]
}

/// Python has no sets of lists.
pub fn groups() -> BTreeSet<Vec<u16>> {
    BTreeSet::new()
}

pub fn pairs() -> BTreeSet<(u8, Vec<u16>)> {
    BTreeSet::new()
}

pub fn fill(buffer: &mut [u8]) {
    buffer.fill(1);
}

#[cfg(feature = "extra")]
pub fn extra() -> u8 {
    42
}
