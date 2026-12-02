export function speak(text: string) {
  if (!window.speechSynthesis) return;
  const localVoice = window.speechSynthesis.getVoices().find(
    voice => voice.localService && voice.lang.toLowerCase().startsWith("ru"),
  );
  if (!localVoice) return;
  const utter = new SpeechSynthesisUtterance(text);
  utter.voice = localVoice;
  utter.lang = "ru-RU";
  utter.rate = 1.05;
  utter.pitch = 1;
  utter.volume = 1;
  window.speechSynthesis.speak(utter);
}

// const speak = (text: string) => {
//   const utterance = new SpeechSynthesisUtterance(text);
//   utterance.lang = "ru-RU";
//   window.speechSynthesis.speak(utterance);
// };
