- run badLocalization, which publishes only z and yaw with 
`ros2 run hornet_localization bad_localization`

- run controller with `ros2 run auv_controls PIDController`

- run the python script `python3 scripts/navigation/POR.py`

### Things I assume will need to do for pool tests
- [ ] publishing to thruster topics correctly activates the correct thruster
- [ ] ensure bad_localization is working with readings correctly
- [ ] adjust thruster coefficient in params
- [ ] adjust PID controller in params
