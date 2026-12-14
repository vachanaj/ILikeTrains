const int PWM_PIN = 44;

void setup() {
  pinMode(PWM_PIN, OUTPUT);
  analogWriteFrequency(PWM_PIN, 21000);  // 20 kHz
  analogWrite(PWM_PIN, 128);             // ~50% duty (0-255)
}

void loop() {
  
}