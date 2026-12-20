# -*- coding: utf-8 -*-
import os
import cv2
import urllib.request
import numpy as np
from flask import Flask, Response
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS
from datetime import datetime
import time
import threading

app = Flask(__name__)

# Variables globales para compartir el frame entre el hilo y Flask
frame_actual = None
lock_frame = threading.Lock()

# IP de la camara
url = 'http://192.168.137.200/capture'

# --- InfluxDB ---
INFLUX_TOKEN = os.environ.get("INFLUX_TOKEN", "")  # export INFLUX_TOKEN=... antes de correr
INFLUX_ORG = "FacultadIng" 
INFLUX_URL = "http://localhost:8086"
INFLUX_BUCKET = "Reto_SoC"

influx_client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
write_api = influx_client.write_api(write_options=SYNCHRONOUS)

# --- YOLO Setup ---
with open("coco.names", "r") as f:
    classes = [line.strip() for line in f.readlines()]

net = cv2.dnn.readNet("yolov4-tiny.weights", "yolov4-tiny.cfg")
model = cv2.dnn_DetectionModel(net)
model.setInputParams(size=(320, 320), scale=1/255, swapRB=True)

CONF_THRESHOLD = 0.65
NMS_THRESHOLD = 0.4

def procesamiento_yolo_background():
    global frame_actual
    ultimo_envio = 0
    ultimo_estado = -1
    
    print("Hilo de procesamiento YOLO iniciado.")
    while True:
        try:
            # Traer los bytes de la imagen
            img_resp = urllib.request.urlopen(url, timeout=1)
            img_bytes = img_resp.read()
            img_np = np.frombuffer(img_bytes, dtype=np.uint8)
            frame = cv2.imdecode(img_np, cv2.IMREAD_COLOR)
            
            if frame is None:
                continue

            # 3. Pasar la imagen por la red
            classes_detected, confidences, boxes = model.detect(frame, CONF_THRESHOLD, NMS_THRESHOLD)

            estado_deteccion = 0

            # 4. Dibujar los resultados
            for (class_id, score, box) in zip(classes_detected, confidences, boxes):
                class_name = classes[int(class_id)]
                
                # Filtro: detectamos "person" o "chair" como obstaculos
                if class_name in ["person", "chair"]:
                    estado_deteccion = 1 
                
                x, y, w, h = box
                # Si es un obstaculo lo marcamos rojo, si no verde
                color = (0, 0, 255) if class_name in ["person", "chair"] else (0, 255, 0)
                
                cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
                cv2.putText(frame, class_name, (x, y - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)

            # --- INYECCION A INFLUXDB ---
            ahora = time.time()
            # Escribimos a la base de datos si el estado cambio, o cada 1 segundo (para no saturar la red)
            if estado_deteccion != ultimo_estado or (ahora - ultimo_envio > 1.0):
                punto = Point("seguridad_entorno") \
                    .field("estado_deteccion", estado_deteccion) \
                    .time(datetime.utcnow(), WritePrecision.NS)
                
                write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=punto)
                
                ultimo_estado = estado_deteccion
                ultimo_envio = ahora

            # Codificar imagen a JPEG para Flask
            ret, buffer = cv2.imencode('.jpg', frame)
            if ret:
                frame_bytes = buffer.tobytes()
                # Actualizar el frame global de manera segura
                with lock_frame:
                    frame_actual = frame_bytes

        except Exception as e:
            print(f"Error procesando frame: {e}")
            time.sleep(1)

def generate_frames():
    # El servidor Flask solo lee el ultimo frame procesado
    while True:
        with lock_frame:
            if frame_actual is not None:
                frame_yield = frame_actual
            else:
                frame_yield = None
                
        if frame_yield is not None:
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + frame_yield + b'\r\n')
                   
        time.sleep(0.05)  # Limitar a ~20 FPS para no saturar la red local

@app.route('/video_feed')
def video_feed():
    # Ruta que devuelve el streaming continuo
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

if __name__ == '__main__':
    # Iniciar el hilo de procesamiento en segundo plano (daemon=True para que se cierre al salir)
    hilo_yolo = threading.Thread(target=procesamiento_yolo_background, daemon=True)
    hilo_yolo.start()

    print("Servidor YOLO Flask iniciado en puerto 5000...")
    print("El video esta disponible en http://localhost:5000/video_feed")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
